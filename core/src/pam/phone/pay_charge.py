"""一单「已经扣款 / 已发起支付」的证据、付后核实的目标、同一按钮连点的计数（纯函数，不碰库、不碰手机）。

背景（11-20 美团太原 ¥359.58）：月付免密，点「提交订单」就扣款，闸门没出卡；任务到步数上限被 Core 原样「接着做」，
从首页重新搜票、在日历上点了 18 次。三件事都缺同一个东西——Core 对「这一单现在是什么状态」没有一个答案：
续做不知道已付、收尾不知道要核实、没批准就扣了款也没人告诉用户。这里只放「状态怎么认、话怎么说」，接线在 phone_pay / phone_use / phone_vision。

屏上字只当「证据」用在偏保守的一侧（不再续做购买、派只读核实、如实告知），不当「已付」的判定：报「已付」只认核实到的订单状态或结束页读页事实。
"""

import re
from dataclasses import dataclass, field

# 屏上出现这些字，说明扣款已经开始 / 已经完成。只在「这件任务已经在确认订单 / 收银台上点过按钮」之后才认（phone_pay.scan_charge），订单列表里别的旧订单写着的不算
PAID_MARKS = re.compile(r"交易成功|支付成功|付款成功|出票成功|已出票|购买成功")
PENDING_MARKS = re.compile(r"免密支付中|支付中")
_AMOUNT = re.compile(r"[¥￥]\s?(\d+(?:,\d{3})*(?:\.\d{1,2})?)")
_ORDER_NO = re.compile(r"订单(?:编)?号[:：\s]*(\d{6,})")

LOOP_TAPS = 4  # 同一按钮（同页面、同位置）已经连点这么多次页面没变，就不再点下一次：「点了没反应」头 2~3 次还可能是慢加载 / 动画，满 4 次仍没变就是真的卡住（用户 11-20 定为默认 4，policy phone.same_tap_max 可配）
VERIFY_STEPS = 12  # 付后核实最多这么多步（只读：打开订单页看一眼状态）


def find_mark(text: str | None) -> dict | None:
    """屏幕文字里的扣款证据：{"level": paid | initiated, "mark": 原字, "amount_minor": 标记附近读到的金额 | None}；没有为 None。成功字样优先于「支付中」。"""
    t = text or ""
    for level, rx in (("paid", PAID_MARKS), ("initiated", PENDING_MARKS)):
        m = rx.search(t)
        if m:
            near = _AMOUNT.search(t[max(0, m.start() - 40): m.end() + 80])
            return {"level": level, "mark": m.group(0), "amount_minor": round(float(near.group(1).replace(",", "")) * 100) if near else None}
    return None


def order_tail(text: str | None) -> str | None:
    """屏上读到的订单号后四位（整个号不进目标、不进日志）。"""
    m = _ORDER_NO.search(text or "")
    return m.group(1)[-4:] if m else None


def yuan(minor: int | None) -> str:
    return "金额未读到" if minor is None else f"¥{minor / 100:.2f}".replace(".00", "")


@dataclass
class Charge:
    """这一单的扣款状态：level paid 已付 / initiated 已发起；approved 事先有没有付款批准记录；amount_minor 读到的金额（可能为空）；why 证据来源（给日志和结论）。"""

    level: str
    approved: bool
    amount_minor: int | None = None
    why: list[str] = field(default_factory=list)
    order_tail: str | None = None
    trip: str | None = None  # 已选航班 / 车次的一行摘要
    people: list[str] = field(default_factory=list)


def summary(c: Charge) -> str:
    """续做 / 核实带的「已经做到哪」：已选航班 / 乘机人 / 订单号后四位 / 金额，不含整个订单号。"""
    bits = [f"已选：{c.trip}" if c.trip else "", f"乘机人：{'、'.join(c.people[:6])}" if c.people else "",
            f"订单号后四位 {c.order_tail}" if c.order_tail else "", f"金额 {yuan(c.amount_minor)}" if c.amount_minor is not None else ""]
    return "；".join(b for b in bits if b)


def verify_goal(c: Charge, app_name: str | None) -> str:
    """付后核实的目标：只读、不付款、不重新搜。结尾固定写「核实结果：…」一行，parse_verify 只认这一行。"""
    where = f"在{app_name}里" if app_name else "在这个 App 里"
    state = "已经发起过支付" if c.level == "initiated" else "已经显示付款成功"
    return (f"只读核实订单：这一单{state}（{summary(c) or '细节没读到'}）。{where}打开「我的 → 订单」或当前订单详情，找到这一单，读它的订单状态"
            "（已出票 / 已支付 / 待支付 / 已取消）。不要搜索、不要重新选票、不要点任何付款 / 提交订单 / 取消 / 改签按钮，看到状态就停。"
            "最后一行写「核实结果：已出票」「核实结果：已支付」「核实结果：待支付」「核实结果：已取消」或「核实结果：未确认」，找不到这一单或读不清一律写未确认。")


_RESULT = re.compile(r"核实结果[:：]\s*(\S+)")


def parse_verify(answer: str | None) -> tuple[str, str]:
    """核实段交回的 answer → (state, 原话)。state：paid 已付 / pending 还没付 / cancelled 已取消 / unconfirmed 没确认（含没写那一行、读不清）。"""
    m = _RESULT.search(answer or "")
    word = m.group(1).strip("。.,，") if m else ""
    if not word or "未确认" in word:
        return "unconfirmed", word
    if "取消" in word:
        return "cancelled", word
    if "待" in word or "未支付" in word or "未付" in word:
        return "pending", word
    if "已出票" in word or "已支付" in word or "已付" in word or "出票" in word:
        return "paid", word
    return "unconfirmed", word


def undisclosed(c: Charge, how: str) -> str:
    """没有事先批准记录却已经扣款：结论 / 聊天里的第一句。how：怎么看出来的（屏上的字）。"""
    return (f"这一单已扣款 {yuan(c.amount_minor)}，事先没有出付款确认卡（{how}）。"
            "请你对一下手机上的订单和扣款；这不是你批准的，我没有拦住。")


NEAR = 60  # 0–999 网格里两次点按相距不到这么多算同一处（真机日历图标三次落点相差 38、45 格；图标 / 按钮本身的宽度就有这么大）


@dataclass
class Loop:
    """同一按钮连点的计数：点的是同一个元素编号、或落点相距不到 NEAR 格，并且点之前那一屏的签名没变，才累加；任一变了从 1 重来。"""

    ref: str = ""
    xy: tuple[int, int] | None = None
    sig: str = ""
    n: int = 0

    def hit(self, a: dict, sig: str) -> int:
        ref = str(a.get("ref") or "")
        try:
            xy: tuple[int, int] | None = (int(float(a["x"])), int(float(a["y"])))
        except (KeyError, TypeError, ValueError):
            xy = None
        if not ref and xy is None:
            self.reset()  # 不是点某个位置的动作（滚动 / 输入 / 等待）：连点中断
            return 0
        same = sig == self.sig and (ref == self.ref if ref else (self.xy is not None and xy is not None and not self.ref
                                                                   and max(abs(xy[0] - self.xy[0]), abs(xy[1] - self.xy[1])) < NEAR))
        self.n = self.n + 1 if same else 1
        self.ref, self.xy, self.sig = ref, xy, sig
        return self.n

    def reset(self) -> None:
        self.ref, self.xy, self.sig, self.n = "", None, "", 0
