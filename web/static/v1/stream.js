// 事件流：用 fetch 读 GET /v2/stream（SSE），自己解析帧；记住最后的 seq，重复或更小的丢弃；断线按 1、2、4……至多 30 秒退避重连并带 after_seq；401 就停。
//
// 接口（概览、舞台、天眼共用）：
//   const s = XV1.stream.create({ api, root, afterSeq, onUnauthorized, autoStart });
//     api：XV1.api.create 的实例（用它的 raw 发请求，带齐请求头；401 时它先通知主壳）；
//     root：取 setTimeout / clearTimeout 的全局（缺省 globalThis）；afterSeq：从哪个 seq 之后读（缺省 0）；
//     onUnauthorized：流回 401 时调用（流已自行停下）；autoStart：第一次 subscribe 时自动 start（缺省 true）。
//   s.subscribe(type | "*", fn) -> unsubscribe：fn(envelope)，envelope 即帧的 data（{seq, type, payload, stage, ...}）。
//   s.lastSeq()：已分发的最大 seq；s.seed(seq)：把起点往后挪（比如舞台已经从 /v2/stage 拿到了 last_seq）。
//   s.start() / s.stop()：开始读 / 停下（可再 start，从 lastSeq 续读）；s.close()：停下并清掉全部订阅（主壳换主人时调用）。
//   s.status()：{running, connected, retryIn}。
//   要独立从头读（天眼）：另建一个实例 XV1.stream.create({ api, afterSeq: 0 })，与主壳那条互不影响。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  const FIRST_DELAY = 1000;
  const MAX_DELAY = 30000;

  /** 把一段 SSE 文本块（不含结尾空行）解析成 {id, event, data}；只有注释行时给 null。 */
  function parseBlock(block) {
    let id = null;
    let event = null;
    const data = [];
    for (const line of block.split("\n")) {
      if (line === "" || line.startsWith(":")) continue;
      const at = line.indexOf(":");
      const field = at === -1 ? line : line.slice(0, at);
      let value = at === -1 ? "" : line.slice(at + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "id") id = value;
      else if (field === "event") event = value;
      else if (field === "data") data.push(value);
    }
    if (!data.length) return null;
    return { id, event, data: data.join("\n") };
  }

  /** 逐块读响应体，每凑齐一帧（空行结尾）就交给 onBlock；读完或出错时返回 / 抛出。 */
  async function readBlocks(body, onBlock) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n?/g, "\n");
      let cut = buffer.indexOf("\n\n");
      while (cut !== -1) {
        onBlock(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 2);
        cut = buffer.indexOf("\n\n");
      }
    }
  }

  /** 建一条事件流（见文件头）。 */
  function create(opts) {
    const o = opts || {};
    if (!o.api || typeof o.api.raw !== "function") throw new Error("stream: api with raw() is required");
    const timers = o.root || root;
    const listeners = new Map();
    const state = { last: Number(o.afterSeq) || 0, running: false, connected: false, generation: 0, controller: null, timer: null, delay: FIRST_DELAY, retryIn: null };

    /** 把一帧交给订阅者：先去重，再按类型与 "*" 分发；单个订阅者出错只记控制台。 */
    function dispatch(frame) {
      let envelope;
      try {
        envelope = JSON.parse(frame.data);
      } catch (err) {
        root.console.error("xv1: stream frame is not JSON", frame.data, err);
        return;
      }
      const seq = Number(envelope && envelope.seq !== undefined ? envelope.seq : frame.id);
      if (!Number.isFinite(seq)) { root.console.error("xv1: stream frame has no seq", envelope); return; }
      if (seq <= state.last) return;
      state.last = seq;
      const type = (envelope && envelope.type) || frame.event;
      for (const key of [type, "*"]) {
        for (const fn of [...(listeners.get(key) || [])]) {
          try { fn(envelope); } catch (err) { root.console.error("xv1: stream subscriber failed: " + key, err); }
        }
      }
    }

    /** 等下一次重连：按当前退避时长定时，随后翻倍（至多 30 秒）。 */
    function scheduleRetry(generation) {
      const wait = state.delay;
      state.delay = Math.min(state.delay * 2, MAX_DELAY);
      state.retryIn = wait;
      state.timer = timers.setTimeout(() => {
        state.timer = null;
        state.retryIn = null;
        if (state.running && generation === state.generation) connect(generation);
      }, wait);
    }

    /** 连一次：成功后清零退避、读到断开；401 停下并通知，其余失败记一条后退避重连。 */
    async function connect(generation) {
      const controller = new AbortController();
      state.controller = controller;
      try {
        const res = await o.api.raw("GET", "/v2/stream", {
          query: { after_seq: state.last }, signal: controller.signal, headers: { Accept: "text/event-stream" },
        });
        if (generation !== state.generation) return;
        state.connected = true;
        state.delay = FIRST_DELAY;
        await readBlocks(res.body, block => {
          const frame = parseBlock(block);
          if (frame && generation === state.generation) dispatch(frame);
        });
      } catch (err) {
        if (generation !== state.generation) return;
        if (err instanceof XV1.ApiError && err.status === 401) {
          stop();
          if (typeof o.onUnauthorized === "function") o.onUnauthorized();
          return;
        }
        root.console.warn("xv1: stream disconnected, will retry", err);
      } finally {
        if (state.controller === controller) { state.controller = null; state.connected = false; }
      }
      if (state.running && generation === state.generation) scheduleRetry(generation);
    }

    /** 开始读（已在读时什么也不做）。 */
    function start() {
      if (state.running) return;
      state.running = true;
      state.delay = FIRST_DELAY;
      connect(++state.generation);
    }

    /** 停下：中止当前连接与待重连的定时；已记住的 seq 保留。 */
    function stop() {
      state.running = false;
      state.generation += 1;
      if (state.timer !== null) { timers.clearTimeout(state.timer); state.timer = null; }
      state.retryIn = null;
      const controller = state.controller;
      state.controller = null;
      state.connected = false;
      if (controller) controller.abort();
    }

    /** 订阅一种事件（或 "*" 全部）；返回取消订阅的函数。第一次订阅时按 autoStart 自动开始。 */
    function subscribe(type, fn) {
      if (typeof type !== "string" || !type) throw new TypeError("stream: subscribe needs a type or \"*\"");
      if (typeof fn !== "function") throw new TypeError("stream: subscribe needs a function");
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
      if (o.autoStart !== false) start();
      return () => {
        const current = listeners.get(type) || [];
        listeners.set(type, current.filter(f => f !== fn));
      };
    }

    return {
      subscribe,
      start,
      stop,
      /** 停下并清掉全部订阅。 */
      close() { stop(); listeners.clear(); },
      lastSeq: () => state.last,
      /** 把起点往后挪到 seq（只进不退）；正在读时下次重连生效，之后到的更小 seq 一律丢弃。 */
      seed(seq) { const n = Number(seq); if (Number.isFinite(n) && n > state.last) state.last = n; },
      status: () => ({ running: state.running, connected: state.connected, retryIn: state.retryIn }),
    };
  }

  XV1.stream = { create, parseBlock };
})(globalThis);
