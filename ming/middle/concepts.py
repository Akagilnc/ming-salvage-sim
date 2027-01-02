"""Shared game concepts; callers select only the concepts their job needs."""

from collections.abc import Callable
from typing import Any

from ming.middle.reading import Records
from ming.middle.view import EntityView

LAND_SURVEY = """清丈：《万历会计录》全国在册近七亿亩，另估隐田近二亿亩。以本省 registered_land（在册）、hidden_land（尚隐）两项总数对照说明试丈所得占比，均以万亩计。清出多少从 hidden_land 减多少，引擎反向增加 registered_land 守恒，按本省在册田同额正赋与三饷升科，照比例分入起运与存留。"""
FISCAL_SUBSTRATE = """钱粮以各省与中央实账为准。各省所收先足三饷加派，以实收为限，次解起运，余为存留；起运按本省逋赋率短解。两者解京再扣漂没与太仓亏损。蠲免（fiscal_surcharge 为负）只减正赋，不减三饷；奏留两者同留。户部各库分收分支：国库（太仓旧饷）收起运与盐商税，支京官俸、京营饷与边镇年例；三饷各入专账，辽饷入新饷库，各军由何库支饷见其 pay_account；挪借须记账归还。年例按镇各立科目，扣运损、中饱后入所属省库（store_wan）。各库照 payment_order 所列先后逐项付，各付到所定成数，银尽即止，未付记欠。年例的欠额在该科目 arrears，是户部所欠，与军队欠饷（欠兵丁）不可相加。中饱（C_中饱，embezzled_wan）是被侵吞、落入私人手中的年例公款，可追赃，追得才有银可用。火耗（meltage）是粮户当月额外缴的银，已供地方官吏用度，不入库、不结存。各省存留先支未定领饷库的驻军，次支外官俸，再支宗室禄米，余银补旧欠（暂缓项除外）。官俸_base、宗室禄米_base、内廷俸_base、妃嫔_base 只能用 payment_policy.defer 暂欠记欠，不得改额率或用 factor < 1 免债。"""

DECREE = """成旨：通看整夜对话，辨明皇帝是否已明确下达明旨或密令及其实际内容。明说「明发圣旨」「传朕旨意」且近侍记下即可成旨，无须拘泥宣读或再准的仪式。商议、仅命拟稿和臣下自行增添的承诺不算皇命。"""
SECRET = """密令：不明发、不经外廷；是不是密令，按皇帝怎么说和整夜上下文判断，不按事务类型或有没有密字判断。"""
HANDLER = """承办人：密令唯一领旨去办、逐件复命的人；只拟旨、宣读而不去办的人不是承办人。密报以承办人一人的立场说话、用他的身份读账，归他取阅。"""
PEOPLE = """知情：people（旨意涉及的人）是旨意所及对象，以及戏文中实际拟旨、宣读或领旨的经手者；均用账本正名，旨意事件记入这些人的履历（经手即知）。不按殿上名单扩散；仅旁听、被提到或拟在日后经手，不因此算实际经手者。people 定的是所及对象与经手；成旨那一轮殿上的人由引擎另记为知情，不进 people。密令的取阅与复命由承办人负责，不由仅知情者代替。"""
ACTING = """暂署：正任空缺，或正任已命而未到任时，由他官暂署，可与正任并存；两栏并存即「正任未到、他官署理」。正任到任交印即撤署；暂署不算正任。暂署者在署期间算在职。"""
INTERIM = """中旨：皇帝明说中旨、不经内阁票拟；仍是明发，经外廷议处。背书（含御笔手敕、御笔强推）本身不等于中旨。中旨名声就是引擎记下的中旨标记事实，模型不另声明。"""
DISCOVERED = """discovered：是否为密令内部查获实情，不按有无字段变化判断；此类事实对非承办人不可见。物理实况正文只写后果，不写密令来源，来源只放在结构化关系里。"""
AUDIENCE = """事务见闻：实况记在所涉实体上，facts 的 audience 为 world；人物变动关联事务不表示本人知情。另将每个人新获知的进展各记一条 audience=personal 的 facts，entity_type=person，entity 是本人，affair 填所属事务正名，changes 为空，text 只写此人此时获知的部分。此种经历只供本人取阅，不把异地实况当成本人已知。
传开的说法单列 reports，不当实况；涉及事务时用 entity_type=affair、entity 填同一事务正名。audience：public 为公开，official 为官员可阅，非官员只读 public。沿用已有事务，确属新事才在 facts 新建。"""
DECREE_EVENT = """DecreeEvent：handled 是实际发生的一道传递、经办（转交、往返），每道各记一条；completed 只表示本旨交代已毕或已被新旨完全取代。跨月续办看事务，平息记往事，再起记在办。无记录、接不住、没有新建事务都不算办结。"""
HELD = """留中：皇帝把本份奏疏或被驳旨压下，不颁也不发回；本次已答，不自动再议，人物日后可自决重新上疏。加派留中时，事件仍未决，征收率如旧。
三饷：辽饷_rate、剿饷_rate、练饷_rate 是皇帝裁定的全国征收率，各以本饷各省基线为 100，停征为 0。单免一省某饷，改该省该饷基线（万两/月，零为停征，可只减其数），全国征收率不动；复征交回 fiscal.settle._meta 所存原数。辽饷每亩九厘为 100，一分二厘约为 133.33。"""
GRANT_COST = """cost_wan：处置向哪个库支银，就在哪个库下填万两数（正数），库中现有的与日后才解到的都算；几库合拨各填各数，与题中金额相符。太仓填「国库」，辽饷专账填「新饷库」，内帑填「内库」。动用已拨事务专款、省库存留或不支银的填 {}。"""
RETURNED = """发回改票（returned）：原拟不办。改拟的办法只由原署名人在改疏里写，他处不代拟、不预告，也不为它另行请裁；各方反应与已有的消耗照记。"""
IMPERIAL_PUSH = """御笔强推：皇帝亲署御笔手敕担名，外廷据此复议一次：准则照办，再驳仍由皇帝裁处。预先中旨的尝试仍照常记录。"""
VERDICT = """明旨过月交外廷议处。臣工据法度、职守与切身利害判「准」或「驳」，说清缘由。皇帝始终可强颁，朝野如何回应、政令能否落实，随人心与局势演变。"""
PUBLIC_DECREES = """context.public_decrees 列上月明旨、御批及封驳后的御裁。verdict 为「准」即颁，空串待议；「驳」除非 ruling.title 明示「强颁」，一律未颁，不得报作已办。无判词也无 ruling 的是御批。颁行不等于办成。"""


def public_decrees(
    read: Records, closing: dict[str, Any],
    stood: Callable[[EntityView, dict[str, dict[str, Any]]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every open decree issued or ruled on in the month and how it stands, whoever was in the hall (ADR 0163)."""
    decrees = [decree for decree in read.month_decrees(closing) if not decree.data["secret"]]
    events = read.decree_events([decree.id for decree in decrees], closing)
    return [{"id": str(decree.id), **stood(decree, events[decree.id])} for decree in decrees]
