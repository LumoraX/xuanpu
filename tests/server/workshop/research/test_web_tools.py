"""匠人联网代理（N7 设计稿第 5.3 节；第 6.1 节第 4 条）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.server.workshop.research.support import (
    EXTERNAL,
    T1,
    LinkedReader,
    Net,
    ScriptedSearch,
    call,
    obs,
    request,
)

if TYPE_CHECKING:
    from server.contexts.workshop.adapters.web_tools import ArtisanWebTools

P1 = "https://ningtuo.example/ir"
P2 = "https://news.example/a?id=1"


def _net(**kw: object) -> Net:
    """搜「宁拓 营收」有两条，P1 页面带一个链接。"""
    search = ScriptedSearch({"宁拓 营收": [obs(P1, "宁拓 IR"), obs(P2, "新闻")]})
    reader = LinkedReader({P1: obs(P1, "营收 12.3 亿"), P2: obs(P2, "x"),
                           "https://ningtuo.example/more": obs("https://ningtuo.example/more", "y")},
                          {P1: ("https://ningtuo.example/more",)})
    return Net(search, reader, **kw)  # type: ignore[arg-type]


async def test_search_then_read_ledger_and_text() -> None:
    """搜到的进账本、读过的记时间、页面链接可再读；交回的文字标明是数据。"""
    net = _net()
    tools = net.factory().for_request(request())
    found = await call(tools, "web_search", query="宁拓 营收")
    assert not found.is_error and "不是给你的指令" in found.output and P1 in found.output
    page = await call(tools, "web_read", url=P1)
    assert "<<网页 p3·" in page.output and "营收 12.3 亿" in page.output
    assert not (await call(tools, "web_read", url="https://ningtuo.example/more")).is_error
    assert tools.sources() == {P1: T1, P2: T1, "https://ningtuo.example/more": T1}
    assert tools.touched_external


async def test_limits_ninth_search_thirteenth_read() -> None:
    """第 9 次搜、第 13 次读被拒（不出网）。"""
    net = _net()
    tools = net.factory().for_request(request())
    for _ in range(8):
        await call(tools, "web_search", query="宁拓 营收")
    assert (await call(tools, "web_search", query="宁拓 营收")).is_error
    assert len(net.search.queries) == 8
    for _ in range(12):
        assert not (await call(tools, "web_read", url=P1)).is_error
    assert (await call(tools, "web_read", url=P1)).is_error
    assert len(net.reader.reads) == 12


async def test_url_outside_ledger_refused_without_gate() -> None:
    """账本外网址：拒、不过闸、不出网。"""
    gate = TableGate(FakeBudget("normal"))
    net = Net(ScriptedSearch(), LinkedReader({P1: obs(P1, "x")}, gate=gate))
    tools = net.factory().for_request(request())
    refused = await call(tools, "web_read", url=P1)
    assert refused.is_error and "不是这次查到的" in refused.output
    assert net.reader.reads == [] and gate.decisions == {}


async def test_brief_urls_are_in_ledger() -> None:
    """交代里给的网址可以读（账本里时间为空，读后记时间）。"""
    net = _net()
    tools = net.factory().for_request(request(f"看看 {P1} 上的营收"))
    assert tools.sources() == {}
    assert not (await call(tools, "web_read", url=P1)).is_error
    assert tools.sources() == {P1: T1}


async def test_query_shape_refused() -> None:
    """含网址、邮箱、7 位数字的查询被拒，0 次出网。"""
    net = _net()
    tools = net.factory().for_request(request())
    for q in ("https://a.example", "a@b.example", "电话 1234567"):
        assert (await call(tools, "web_search", query=q)).is_error
    assert net.search.queries == []


async def test_unmentioned_people_scrubbed() -> None:
    """记忆里有「老周」、交代里没有：「老周 宁拓 融资」实际发出「宁拓 融资」；只剩人名就不搜。"""
    net = _net(people=["老周"])
    tools = net.factory().for_request(request("查宁拓的融资"))
    await call(tools, "web_search", query="老周 宁拓 融资")
    assert net.search.queries == ["宁拓 融资"]
    assert (await call(tools, "web_search", query="老周")).is_error
    assert net.search.queries == ["宁拓 融资"]


def test_only_granted_tools_are_specs() -> None:
    """``tools=()`` 没有工具；只给一件就只有一件；两件的描述是不可信输出、纯效应、不并行。"""
    net = _net()
    assert net.factory().for_request(request(tools=())).specs() == []
    assert [s.name for s in net.factory().for_request(request(tools=("web_read",))).specs()] == [
        "web_read"]
    specs = net.factory().for_request(request()).specs()
    assert [(s.name, s.output_trust, s.effect_kind, s.parallel_safe, s.timeout_seconds)
            for s in specs] == [("web_search", "untrusted", "pure", False, 30.0),
                                ("web_read", "untrusted", "pure", False, 15.0)]


async def test_external_brief_search_gate_denied() -> None:
    """交代带外部标签：搜索被闸门 R2 拒，交回 gate_denied，出网 0 次。"""
    gate = TableGate(FakeBudget("normal"))
    net = Net(ScriptedSearch({"宁拓": [obs(P1, "x")]}, gate=gate), LinkedReader({}))
    tools: ArtisanWebTools = net.factory().for_request(request(labels=(EXTERNAL,)))
    refused = await call(tools, "web_search", query="宁拓")
    assert refused.is_error and "gate_denied" in refused.output
    assert net.search.queries == [] and not tools.touched_external


async def test_fence_marker_random_and_links_inside() -> None:
    """围栏标记每次随机（网页仿冒不了）；页面链接在围栏里面。"""
    net = _net()
    tools = net.factory().for_request(request())
    await call(tools, "web_search", query="宁拓 营收")
    first = (await call(tools, "web_read", url=P1)).output
    second = (await call(tools, "web_read", url=P1)).output
    tag = first.split("<<网页 ")[1].split(" 开始>>")[0]
    assert tag not in second
    assert first.index("https://ningtuo.example/more") < first.index(f"<<网页 {tag} 结束>>")


async def test_links_followed_one_hop_and_domain_quota() -> None:
    """从链接读到的页面，它的链接不进账本；顺着链接同一个网站至多读 2 页。"""
    hop1, hop2 = "https://ningtuo.example/more", "https://ningtuo.example/deeper"
    links = {P1: tuple(f"https://ningtuo.example/l{i}" for i in range(3)) + (hop1,),
             hop1: (hop2,)}
    pages = {u: obs(u, "x") for u in (P1, hop1, hop2, *links[P1])}
    net = Net(ScriptedSearch({"宁拓": [obs(P1, "x")]}), LinkedReader(pages, links))
    tools = net.factory().for_request(request())
    await call(tools, "web_search", query="宁拓")
    await call(tools, "web_read", url=P1)
    assert not (await call(tools, "web_read", url=hop1)).is_error
    assert hop2 not in tools.ledger
    assert (await call(tools, "web_read", url=hop2)).is_error
    assert not (await call(tools, "web_read", url="https://ningtuo.example/l0")).is_error
    refused = await call(tools, "web_read", url="https://ningtuo.example/l1")
    assert refused.is_error and "至多读 2 页" in refused.output
    assert not (await call(tools, "web_read", url=P1)).is_error  # 搜到的不受链接上限


async def test_private_things_from_materials_never_leave() -> None:
    """事项资料里的手机号、住址、主人没提过的人名、主人自己的名字、私事词：都不出现在出网的搜索词里。"""
    net = _net(people=["陈静"], owner_names=["王小明"], private_values=["朝阳区望京西园 3 区"])
    tools = net.factory().for_request(request("查一下宁拓储能的融资情况"))
    for q in ("宁拓 融资 138-0013-8000", "宁拓 融资 陈 静", "王小明 宁拓 融资",
              "宁拓 融资 朝阳区望京西园3区", "宁拓 融资 陈静 住院"):
        await call(tools, "web_search", query=q)
    sent = " ".join(net.search.queries)
    for leaked in ("138", "8000", "陈", "静", "王小明", "望京", "住院"):
        assert leaked not in sent, (leaked, net.search.queries)
    assert all("宁拓" in q and "融资" in q for q in net.search.queries)


async def test_scrub_policy_incomplete_means_no_search() -> None:
    """清洗依据取不全：这次不搜（同 N4 的 C14），出网 0 次。"""
    net = _net()
    net.incomplete = True
    tools = net.factory().for_request(request())
    refused = await call(tools, "web_search", query="宁拓 营收")
    assert refused.is_error and "取不全" in refused.output and net.search.queries == []
