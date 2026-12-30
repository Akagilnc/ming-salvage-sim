"""Shared game concepts; callers select only the concepts their job needs."""

from collections.abc import Callable
from typing import Any

from ming.middle.reading import Records
from ming.middle.view import EntityView

DECREE = """成旨：以皇帝的意思为准，不限于「准」字。整夜转译时逐道核对皇帝原话与定稿，臣子说颁行不能代替皇帝认可。
皇帝吩咐谁，就由谁拟成正式圣旨念给皇帝。念后认可即成旨；皇帝已交代清楚、明令照发的，念出的稿子符合原意就成旨，不必再准。擅改之处不在授权之内。只令拟稿而未表态是默拒，驳了也不成旨。
皇帝直接下密令，承办人当面完整、忠实地复述领命即成旨。复述就是定稿，不必另念正式旨稿；承办人自行加的承诺不入定稿。"""
SECRET = """密令：不明发、不经外廷；是不是密令，按皇帝怎么说和整夜上下文判断，不按事务类型或有没有密字判断。"""
HANDLER = """承办人：密令唯一领旨去办、逐件复命的人；只拟旨、宣读而不去办的人不是承办人。密报以承办人一人的立场说话、用他的身份读账，归他取阅。"""
PEOPLE = """知情：people（旨意涉及的人）是旨意所及对象，以及戏文中实际拟旨、宣读或领旨的经手者；均用账本正名，旨意事件记入这些人的履历（经手即知）。不按殿上名单扩散；仅旁听、被提到或拟在日后经手，不因此算实际经手者。people 定的是所及对象与经手；成旨那一轮殿上的人由引擎另记为知情，不进 people。密令的取阅与复命由承办人负责，不由仅知情者代替。"""
ACTING = """暂署：正任空缺，或正任已命而未到任时，由他官暂署，可与正任并存；两栏并存即「正任未到、他官署理」。正任到任交印即撤署；暂署不算正任。暂署者在署期间算在职。"""
INTERIM = """中旨：皇帝明说中旨、不经内阁票拟；仍是明发，经外廷议处。背书（含御笔手敕、御笔强推）本身不等于中旨。中旨名声就是引擎记下的中旨标记事实，模型不另声明。"""
DISCOVERED = """discovered：是否为密令内部查获实情，不按有无字段变化判断；此类事实对非承办人不可见。物理实况正文只写后果，不写密令来源，来源只放在结构化关系里。"""
AUDIENCE = """事务见闻：实况记在所涉实体上，facts 的 audience 为 world；人物变动关联事务不表示本人知情。另将每个人新获知的进展各记一条 audience=personal 的 facts，entity_type=person，entity 是本人，affair 填所属事务正名，changes 为空，text 只写此人此时获知的部分。此种经历只供本人取阅，不把异地实况当成本人已知。
传开的说法单列 reports，不当实况；涉及事务时用 entity_type=affair、entity 填同一事务正名。audience：public 为公开，official 为官员可阅，非官员只读 public。沿用已有事务，确属新事才在 facts 新建。"""
DECREE_EVENT = """DecreeEvent：handled 是实际发生的一道传递、经办（转交、往返），每道各记一条；completed 只表示本旨交代已毕或已被新旨完全取代。跨月续办看事务，平息记往事，再起记在办。无记录、接不住、没有新建事务都不算办结。"""
HELD = """留中：皇帝把本份奏疏或被驳旨压下，不颁也不发回；本次已答，不自动再议，人物日后可自决重新上疏。饷率留中不声明结局、不改征收。"""
IMPERIAL_PUSH = """御笔强推：皇帝亲署御笔手敕担名，外廷据此复议一次：准则照办，驳即抗旨不颁；无论准驳都不再呈请。预先中旨的尝试仍照常记录。"""
VERDICT = """外廷判词：合规判「准」。荒唐、苛酷、越制之旨（比武决首辅、开赌、勒僧道还俗、罢抄大臣等）判「驳」，皇帝可强颁，自负朝野反弹、民怨。大削百官常俸、宗室岁禄或宫廷正用，直伤衙门、宗藩或内廷命脉，须严审判「驳」封还，仍可强颁。仅废立储君、割让大明本土、毁太庙宗社三项判「中旨亦不可颁」，不得强颁。明旨过月才议处，皇帝认可成旨不等于外廷准行。"""
PUBLIC_DECREES = """context.public_decrees 列上月明旨、御批及封驳后的御裁。verdict 为「准」即颁，空串待议；「驳」或「中旨亦不可颁」除非 ruling.title 明示「强颁」，一律未颁，不得报作已办。无判词也无 ruling 的是御批。颁行不等于办成。"""


def public_decrees(
    read: Records, closing: dict[str, Any],
    stood: Callable[[EntityView, dict[str, dict[str, Any]]], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every open decree issued or ruled on in the month and how it stands, whoever was in the hall (ADR 0163)."""
    decrees = [decree for decree in read.month_decrees(closing) if not decree.data["secret"]]
    events = read.decree_events([decree.id for decree in decrees], closing)
    return [{"id": str(decree.id), **stood(decree, events[decree.id])} for decree in decrees]
