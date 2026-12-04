// 卡片是快照，状态要现取（N8 稿第 5.2 节）：按 id 取现时视图并缓存，同一 id 并成一个请求，全页同时至多 4 个在途，
// 事件流来了相关事件就作废缓存、给还在看的订阅者重取一次。
//
// XV1.v2.live：
//   of({ api, stream, document }) -> 实例：同一页（document）共用一个实例（卡片与概览看到的是同一份缓存）；
//     api 或 stream 换了（换了会话）就丢掉旧的、建新的。create({ api, stream, maxInFlight }) 另建一个独立实例（测试用）。
//   实例：
//     watch(kind, id, onView, onError) -> unsubscribe：先给缓存里的（有就同步回调），没有就取；之后每次作废重取都再回调。
//       onView(view)；onError(reason, error)，reason 是 "gone"（404，这份已经不在了）或 "failed"（网络或服务端错误，留快照、可重试）。
//     get(kind, id) -> Promise<{ state: "ok" | "gone" | "failed", view, error }>：取一次（有缓存就用缓存），永不拒绝。
//     peek(kind, id) -> 同上的结果 | null：只看缓存。
//     invalidate(kind, id)：作废这一份（授权是整张表一起作废），有人在看就重取并通知。retry 同 invalidate。
//     listen(type, fn) -> unsubscribe：经同一条事件流订阅一种事件（每种只向流订阅一次，按需才订）。
//     stats() -> { inFlight, maxInFlight, requests, listeners, watchers }：测试用（后两项是现有的事件订阅与视图订阅数）。dispose()：撤下全部订阅。
//   作废后，作废前发出的请求晚回来也不再交给订阅者（按每份的代次比对），免得旧视图盖掉新的。
//   认得的种类（define(kind, spec) 可再加）：
//     grant：GET /v2/grants?state=all 一次取全表（每位主人至多 100 条），按 id 找，表里没有算 gone；
//     draft：GET /v2/outbound/drafts/{id}；inquiry：GET /v2/inquiries/{id}；consult：GET /v2/workshop/consults/{id}。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v2 = XV1.v2 || {};
  const MAX_IN_FLIGHT = 4;
  const GOVERNANCE = ["governance.DecisionMade", "governance.SilenceSettled", "governance.DecisionWithdrawn"];

  // 每种视图：怎么取（path 给单份地址；list 给整表地址与从表里找一份的办法）、哪些事件作废它（payload 里的 id 键）
  const KINDS = {
    grant: {
      list: { path: "/v2/grants", query: { state: "all" }, pick: (body, id) => (body.grants || []).find(g => g.id === id) || null },
      events: ["GrantProposed", "GrantConfirmed", "GrantExtended", "GrantRevoked", "GrantExpired", "GrantUsed"].map(n => "governance." + n),
      idKey: "grant_id",
    },
    draft: {
      path: id => "/v2/outbound/drafts/" + encodeURIComponent(id),
      events: ["DraftEdited", "Sent", "SendFailed", "DraftDiscarded", "InviteCancelled"].map(n => "outbound." + n),
      idKey: "draft_id",
      // 在等的拟稿：判定定了、久不回办了、收回了，拟稿的状态也跟着变
      related: { events: GOVERNANCE, key: "decision_id", field: "decision_id" },
    },
    inquiry: {
      path: id => "/v2/inquiries/" + encodeURIComponent(id),
      events: ["InquiryProgressed", "InquiryResolved", "InquiryShelved"].map(n => "steward." + n),
      idKey: "inquiry_id",
    },
    consult: {
      path: id => "/v2/workshop/consults/" + encodeURIComponent(id),
      events: ["workshop.ConsultStarted", "workshop.ConsultConcluded"],
      idKey: "consult_id",
    },
  };
  const pages = new WeakMap();

  /** 新加或改一种视图的取法。 */
  function define(kind, spec) {
    KINDS[kind] = spec;
  }

  /** 把一次失败归成 gone（404）或 failed（其余）。 */
  function failure(err) {
    return { state: err instanceof XV1.ApiError && err.status === 404 ? "gone" : "failed", view: null, error: err };
  }

  /** 建一个实例（见文件头）。 */
  function create(opts) {
    const o = opts || {};
    if (!o.api || typeof o.api.get !== "function") throw new Error("live: api with get() is required");
    const limit = o.maxInFlight || MAX_IN_FLIGHT;
    const cache = new Map();
    const pending = new Map();
    const lists = new Map();
    const watchers = new Map();
    const hubs = new Map();
    const queue = [];
    // 每份的代次：作废一次加一；只把发起时代次仍是当前的结果交给订阅者
    const gens = new Map();
    const gen = key => gens.get(key) || 0;
    const counters = { inFlight: 0, maxInFlight: 0, requests: 0 };
    let disposed = false;

    /** 排队发一个请求：同时至多 limit 个在途，其余等前面的回来。 */
    function schedule(path, query) {
      return new Promise((resolve, reject) => {
        queue.push({ path, query, resolve, reject });
        pump();
      });
    }

    /** 从队头放请求出去，直到在途满了。 */
    function pump() {
      while (counters.inFlight < limit && queue.length) {
        const job = queue.shift();
        counters.inFlight += 1;
        counters.requests += 1;
        counters.maxInFlight = Math.max(counters.maxInFlight, counters.inFlight);
        o.api.get(job.path, job.query).then(job.resolve, job.reject).finally(() => { counters.inFlight -= 1; pump(); });
      }
    }

    /** 取整张表（同一张表并成一个请求）。 */
    function fetchList(kind, spec) {
      if (!lists.has(kind)) lists.set(kind, schedule(spec.list.path, spec.list.query));
      return lists.get(kind);
    }

    /** 取一份：先看缓存与在途的，再发请求；结果写进缓存。 */
    function get(kind, id) {
      const spec = KINDS[kind];
      if (!spec) return Promise.reject(new Error("live: unknown kind " + kind));
      const key = kind + ":" + id;
      if (cache.has(key)) return Promise.resolve(cache.get(key));
      if (pending.has(key)) return pending.get(key);
      const request = spec.list
        ? fetchList(kind, spec).then(body => { const view = spec.list.pick(body, id); return view ? { state: "ok", view, error: null } : { state: "gone", view: null, error: null }; })
        : schedule(spec.path(id)).then(view => ({ state: "ok", view, error: null }));
      const settled = request.catch(failure).then(outcome => {
        if (pending.get(key) === settled) { pending.delete(key); if (!disposed) cache.set(key, outcome); }
        return outcome;
      });
      pending.set(key, settled);
      return settled;
    }

    /** 把结果交给一位订阅者；订阅者出错只记控制台。 */
    function deliver(watcher, outcome) {
      try {
        if (outcome.state === "ok") watcher.onView(outcome.view);
        else if (typeof watcher.onError === "function") watcher.onError(outcome.state, outcome.error);
      } catch (err) {
        root.console.error("xv1: live subscriber failed", err);
      }
    }

    /** 给看着这一份的订阅者取一次并通知。 */
    function refetch(kind, id) {
      const key = kind + ":" + id;
      const list = watchers.get(key);
      if (!list || !list.size) return;
      const at = gen(key);
      get(kind, id).then(outcome => { if (gen(key) === at) for (const watcher of [...list]) deliver(watcher, outcome); });
    }

    /** 作废一份（整表取的种类作废整张表），有人在看就重取。 */
    function invalidate(kind, id) {
      const spec = KINDS[kind];
      if (spec && spec.list) {
        lists.delete(kind);
        const prefix = kind + ":";
        for (const key of [...cache.keys(), ...pending.keys()]) if (key.startsWith(prefix)) { cache.delete(key); pending.delete(key); }
        for (const key of [...watchers.keys()]) if (key.startsWith(prefix)) { gens.set(key, gen(key) + 1); refetch(kind, key.slice(prefix.length)); }
        return;
      }
      gens.set(kind + ":" + id, gen(kind + ":" + id) + 1);
      cache.delete(kind + ":" + id);
      pending.delete(kind + ":" + id);
      refetch(kind, id);
    }

    /** 经事件流订阅一种事件；每种只向流订阅一次。 */
    function listen(type, fn) {
      let hub = hubs.get(type);
      if (!hub) {
        hub = { fns: new Set(), off: null };
        hubs.set(type, hub);
        if (o.stream && typeof o.stream.subscribe === "function") {
          hub.off = o.stream.subscribe(type, envelope => {
            for (const f of [...hub.fns]) {
              try { f(envelope); } catch (err) { root.console.error("xv1: live listener failed: " + type, err); }
            }
          });
        }
      }
      hub.fns.add(fn);
      return () => { hub.fns.delete(fn); };
    }

    /** 一种视图第一次有人看时，订阅作废它的事件。 */
    const wired = new Set();
    function wire(kind) {
      if (wired.has(kind)) return;
      wired.add(kind);
      const spec = KINDS[kind];
      for (const type of spec.events || []) {
        listen(type, envelope => { const id = envelope && envelope.payload && envelope.payload[spec.idKey]; if (id) invalidate(kind, String(id)); });
      }
      if (!spec.related) return;
      for (const type of spec.related.events) {
        listen(type, envelope => {
          const ref = envelope && envelope.payload && envelope.payload[spec.related.key];
          if (!ref) return;
          for (const [key, outcome] of cache) {
            if (key.startsWith(kind + ":") && outcome.view && outcome.view[spec.related.field] === ref) invalidate(kind, key.slice(kind.length + 1));
          }
        });
      }
    }

    /** 看一份（见文件头）。 */
    function watch(kind, id, onView, onError) {
      if (!KINDS[kind]) throw new Error("live: unknown kind " + kind);
      if (typeof onView !== "function") throw new TypeError("live: watch needs onView");
      wire(kind);
      const key = kind + ":" + id;
      const watcher = { onView, onError };
      if (!watchers.has(key)) watchers.set(key, new Set());
      watchers.get(key).add(watcher);
      if (cache.has(key)) deliver(watcher, cache.get(key));
      else {
        const at = gen(key);
        get(kind, id).then(outcome => { if (gen(key) === at && watchers.get(key) && watchers.get(key).has(watcher)) deliver(watcher, outcome); });
      }
      return () => { const list = watchers.get(key); if (list) list.delete(watcher); };
    }

    return {
      watch, get, invalidate, listen,
      retry: invalidate,
      peek: (kind, id) => cache.get(kind + ":" + id) || null,
      stats: () => {
        const sum = sets => [...sets].reduce((n, set) => n + set.size, 0);
        return { ...counters, listeners: sum([...hubs.values()].map(hub => hub.fns)), watchers: sum(watchers.values()) };
      },
      api: o.api, stream: o.stream || null,
      /** 撤下全部事件订阅，之后的结果不再进缓存。 */
      dispose() {
        disposed = true;
        for (const hub of hubs.values()) if (hub.off) hub.off();
        hubs.clear();
        watchers.clear();
      },
    };
  }

  /** 同一页共用的实例（见文件头）。 */
  function of(deps) {
    const d = deps || {};
    const doc = d.document || root.document;
    const current = pages.get(doc);
    if (current && current.api === d.api && current.stream === (d.stream || null)) return current;
    if (current) current.dispose();
    const fresh = create({ api: d.api, stream: d.stream });
    pages.set(doc, fresh);
    return fresh;
  }

  /**
   * 卡片上下文（对话、概览、「更多」共用一个形状）：deps 是主壳给页面的依赖，extra 再并进去（对话的 sendText、prefill）。
   * ownerName、timezone 取 deps.me；live 是本页共用的现时取用实例。
   */
  function context(deps, extra) {
    const me = deps.me || {};
    return Object.assign({
      api: deps.api, t: deps.t, document: deps.document, formatDateTime: deps.formatDateTime, now: () => Date.now(),
      stream: deps.stream || null, ownerName: me.display_name || "", timezone: me.timezone || null,
      live: of({ api: deps.api, stream: deps.stream || null, document: deps.document }),
    }, extra || {});
  }

  XV1.v2.live = { create, of, define, context, kinds: () => Object.keys(KINDS) };
})(globalThis);
