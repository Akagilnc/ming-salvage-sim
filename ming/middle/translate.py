"""One retry owner for declarations. Exhaustion alone becomes an unhandled fact."""

import json
from collections.abc import Sequence
from typing import Any, cast

from pydantic import BaseModel
from sqlalchemy import JSON, func, true, type_coerce
from pydantic_ai.models import Model
from pydantic_ai import (
    Agent,
    PromptedOutput,
    RunContext,
    capture_run_messages,
)
from pydantic_ai.exceptions import ToolRetryError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, RetryFeedbackPart
from pydantic_ai.profiles import DEFAULT_PROMPTED_OUTPUT_TEMPLATE

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Item, Ledger
from ming.middle.fiscal import levers, payable_army, settling
from ming.middle.declaration import (
    FIELD_SCHEMAS,
    Declaration,
    NightDeclaration,
    Unhandled,
    changed_entities,
)
from ming.middle.appointments import (
    SEAT_CAPACITY, SEAT_INTENT, SEAT_TERRITORY, check_appointment,
)
from ming.middle.rules import (
    REFERENCE_ACTION, check_changes, check_rules, fail, name_expected, reference_key, reference_kind,
    require_location, require_reference,
)
from ming.middle.dispatch import (
    Translation, check_decrees, funding_recipient, prepare,
)
from ming.middle.records import TranslationMaterials, read_records
from ming.middle.invoke import invoke
from ming.middle.fields import FIELDS_BY_KIND, LEVIES, check_rigid_value

CATALOGUES = ("person", "historical_event", "fiscal", "account", "office", "territory", "incumbency")
APPOINTMENT_RULES = f"""人物来自开局名册。{"、".join(CATALOGUES)} 的声明均为 create=false。新设事务（affair）、新建军队（army）等为 create=true，已有实体为 false。
任免只声明 incumbency：entity 用史书官名（京官如户部右侍郎、南京户部尚书；外官如陕西巡抚、保定府新城县知县）。官职、属地由目录正名或别名精确解析，同名属地须带上级全名。holders、acting 和改制对象（incumbency.multiple 或 office.multiple）按字段表填写。首次任职或单地定额由引擎创建在任记录；人物不存 office、office_region、office_type 等任职字段。
普通官职改制和任免按 facts 顺序生效，改制本身不罢免、不迁任。{SEAT_TERRITORY}{SEAT_CAPACITY}{SEAT_INTENT}
升转新实职即离原任；旨里写明兼领、仍管或以原官出任的才保留旧职。没有这类写明时，在同份声明里从原任 holders 去掉此人；旧职本来无在任记录不必声明。新官替换同官同地原任，不动同官别地。任免不改变人物状态、所在、在场或行程。罢去全部官职时，在同份声明中把罢官原因写进此人的 identity_description 作为处境。
尚书现任只算掌部的一员；阁臣的尚书兼衔只记身份与履历文字，不写入在任记录。内阁首辅为单员职务，须为在任阁臣；同份声明可先任大学士再任首辅。离开全部阁职时同时卸首辅，新首辅只替原首辅这一职、不免其大学士。次辅只记身份。"""

_RULE_FIELDS = {
    ("region", "registered_land"), ("region", "fund_transfer"), ("world", "game_over"), ("world", "era"),
    ("region", "controlled_by"), ("army", "owner_power"),
    ("person", "location"), ("person", "travel_speed"), ("person", "status"),
    ("person", "identity_description"), ("army", "pay_account"), ("army", "payment_policy"),
    ("building", "output_metric"), ("office", "multiple"),
}
_RULE_KINDS = frozenset(("account", "affair", "fiscal", "historical_event", "incumbency"))


def _strip_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: _strip_titles(v)
            for k, v in cast(dict[str, Any], node).items()
            if not (k == "title" and isinstance(v, str))
        }
    if isinstance(node, list):
        return [_strip_titles(item) for item in cast(list[Any], node)]
    return node


def answer_format(output: type[BaseModel]) -> str:
    """The library's schema prompt with the Chinese as written. The library's own copy escapes every character and
    has no setting for it, so agents turn that copy off (`template=False`) and carry this in their instructions."""
    schema = _strip_titles(output.model_json_schema())
    return DEFAULT_PROMPTED_OUTPUT_TEMPLATE.format(schema=json.dumps(schema, ensure_ascii=False))


def _compact_fields() -> Item:
    schemas = {schema.__name__: _strip_titles(schema.model_json_schema())
               for schema in dict.fromkeys(FIELD_SCHEMAS.values())}
    allowed: dict[str, Any] = {}
    for kind, rules in FIELDS_BY_KIND.items():
        if kind == "distance":
            allowed[kind] = "只读里程表，勿改"
            continue
        detailed: dict[str, Any] = {}
        plain: list[str] = []
        for field, rule in rules.items():
            is_ruled = (
                rule.mode != "value" or rule.bounds is not None or rule.numeric
                or kind in _RULE_KINDS or (kind, field) in _RULE_FIELDS
            )
            if is_ruled:
                tags: list[str] = []
                if rule.mode == "delta":
                    tags.append("delta")
                elif rule.numeric:
                    tags.append("新值")
                if rule.unit not in ("无单位",):
                    tags.append(rule.unit)
                if rule.bounds is not None:
                    tags.append(f"{rule.bounds[0]:g}..{rule.bounds[1]:g}")
                prefix = f"[{'/'.join(tags)}] " if tags else ""
                detailed[field] = prefix + rule.meaning
            elif rule.unit not in ("无单位", "量表点，原样记新值"):
                plain.append(f"{field}({rule.unit})")
            else:
                plain.append(field)
        if plain:
            detailed["_other(交新值，不交增减)"] = plain
        allowed[kind] = detailed
    return {"field_schemas": schemas, "allowed_fields": allowed}


# The writable fields and value shapes, for every call that writes a declaration.
FIELD_TABLE: Item = _compact_fields()


def check(ledger: Ledger, out: Declaration, has_decree: bool) -> None:
    if out.decree_events and not has_decree:
        fail("decree_events", out.model_dump()["decree_events"], [], "本件无所属旨意。")
    fields = FIELDS_BY_KIND
    for i, fact in enumerate(out.facts):
        path = f"facts[{i}]"
        if fact.discovered and not has_decree:
            fail(path + ".discovered", True, False, "本件无所属旨意。")
        if fact.entity_type not in fields:
            fail(
                path + ".entity_type",
                fact.entity_type,
                list(fields),
                "entity_type 改成 expected 里的类型，重交整份。",
            )
        if fact.create and fact.entity_type in CATALOGUES:
            key = reference_key(ledger, fact.entity_type, fact.entity) or fact.entity
            fail(
                path + ".create",
                True,
                {"create": False, **name_expected(ledger, fact.entity_type, key)},
                "这类实体不能新建。create 改 false，按 expected 类别用 read_records 查正名或参考候选核对 entity，重交整份。",
            )
        if fact.create and not fact.entity.strip():
            fail(path + ".entity", fact.entity, "非空白的新实体名", "新建实体须填写名字，补上 entity，重交整份。")
        check_changes(fact, i)
    for i, fact in enumerate(out.facts):
        if fact.entity_type == "incumbency":
            check_appointment(ledger, out, i, require_reference)
        else:
            key = reference_key(ledger, fact.entity_type, fact.entity, out.facts[:i])
            if (key is not None) == fact.create:
                fail(
                    f"facts[{i}].entity", key or fact.entity,
                    {"create": key is None and fact.entity_type not in CATALOGUES, **name_expected(ledger, fact.entity_type, key or fact.entity)},
                    "按 expected 类别用 read_records 查正名或参考候选核对 entity 与 create；确无该实体不得换成另一实体，重交整份。",
                )
            if key is not None:
                fact.entity = key
    check_references(out, ledger)
    check_fiscal(out, ledger)
    check_rules(out, ledger)


def check_funding(out: Declaration, ledger: Ledger, expenses: dict[str, str]) -> dict[str, list[str | Item]]:
    accounts = changed_entities(out.facts, "account", "payment_order")
    funding = {r["key"]: r["funding"] for r in ledger.entities(kind="affair", query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["monthly_funding"].label("funding"),
    ).where(E.data["monthly_funding"]["account"].as_string().in_(accounts)))} if accounts else {}
    for i, j, key, change in (
        (i, j, f.entity, c) for i, f in enumerate(out.facts) if f.entity_type == "affair"
        for j, c in enumerate(f.changes) if c.field == "monthly_funding"
    ):
        account = require_reference(ledger, ("account", change.value["account"]),
                                    f"facts[{i}].changes[{j}].value.account", "出款库用账本正名，重交整份。")
        change.value = funding[key] = {**change.value, "account": account}
    if not accounts:
        return {}
    orders: dict[str, list[str | Item]] = {account: [] for account in accounts}
    for key, account in expenses.items():
        if account in orders:
            orders[account].append(key)
    for order in orders.values():
        order.append("军饷")
    for key, grant in funding.items():
        if grant["account"] in orders:
            orders[grant["account"]].append(funding_recipient(key))
    return orders


def check_fiscal(out: Declaration, ledger: Ledger) -> None:
    fields = {(f.entity_type, c.field) for f in out.facts for c in f.changes}
    columns = {
        ("fiscal", "value"): ("budget_role",),
        ("fiscal", "payment_policy"): ("direction",),
        ("account", "payment_order"): ("direction", "account"),
        ("fiscal", "account"): ("direction", "account"),
    }
    needed = dict.fromkeys(key for field in columns if field in fields for key in columns[field])
    config: Sequence[Item] = ledger.entities(kind="fiscal", query=ENTITY_ROWS.with_only_columns(
        E.key, *(E.data[key].as_string().label(key) for key in needed),
    )) if needed else []
    expenses: dict[str, str] = {r["key"]: r.get("account", "") for r in config if r.get("direction") == "expense"}
    expenses |= {f.entity: c.value for f in out.facts for c in f.changes
                 if (f.entity_type, c.field) == ("fiscal", "account") and f.entity in expenses}
    orders = check_funding(out, ledger, expenses)
    # A fiscal lever only on an entity the month accounts read it from.
    fiscal = func.json_each(E.data, "$.fiscal").table_valued("key")
    levied = [("region", field) for field in ("fiscal_surcharge", *LEVIES.values())]
    targets = {
        ("fiscal", "value"): levers(config) if ("fiscal", "value") in fields else [],
        ("fiscal", "payment_policy"): list(expenses),
        ("fiscal", "account"): [r["key"] for r in config if r.get("account")],
        ("account", "army_order"): ["国库"],
        **dict.fromkeys(levied, [
            r["key"] for r in ledger.entities(kind="region", query=ENTITY_ROWS.with_only_columns(
                E.key, type_coerce(func.json_group_array(fiscal.c.key), JSON).label("fiscal_keys"),
            ).join(fiscal, true()).group_by(E.id)) if settling(r["fiscal_keys"])
        ] if fields.intersection(levied) else []),
    }
    attributes = func.json_each(E.data).table_valued("key", "value")
    armies = [r["key"] for r in ledger.entities(kind="army", query=ENTITY_ROWS.with_only_columns(
        E.key, type_coerce(func.json_group_object(attributes.c.key, attributes.c.value), JSON).label("data"),
    ).join(attributes, attributes.c.key.in_(("owner_power", "salary_rate"))).group_by(E.id)) if payable_army(r["data"])
    ] if ("account", "army_order") in fields else []
    for i, fact in enumerate(out.facts):
        for j, change in enumerate(fact.changes):
            path = f"facts[{i}].changes[{j}]"
            allowed = targets.get((fact.entity_type, change.field))
            if allowed is not None and fact.entity not in allowed:
                check_rigid_value(fact, change.field, change.value)
                fail(
                    f"facts[{i}].entity",
                    fact.entity,
                    allowed,
                    "写错名的，对象改成 expected 里的正名；本就不可改的，删去此项。重交整份。",
                )
            if (fact.entity_type, change.field) == ("historical_event", "terminal_reason"):
                if not isinstance(change.value, str) or not change.value.strip():
                    fail(path + ".value", change.value, "非空文字", "据实填写历史事件结局。")
            if fact.entity_type == "account" and change.field in {
                "payment_order",
                "army_order",
            }:
                choices = armies if change.field == "army_order" else orders[fact.entity]
                # A complete order: every choice exactly once.
                value = change.value
                if not (
                    isinstance(value, list)
                    and len(cast(list[Any], value)) == len(choices)
                    and all(cast(list[Any], value).count(choice) == 1 for choice in choices)
                ):
                    fail(
                        path + ".value",
                        change.value,
                        choices,
                        "按 expected 的项目引用交完整顺序，每个一次，重交整份。",
                    )


def check_references(out: Declaration, ledger: Ledger) -> None:
    for i, fact in enumerate(out.facts):
        for j, change in enumerate(fact.changes):
            path = f"facts[{i}].changes[{j}].value"
            kind = reference_kind(fact.entity_type, change)
            if change.field == "fund_transfer":
                target = change.value["target"]
                target["entity"] = require_reference(ledger, (target["entity_type"], target["entity"]),
                                                     path + ".target", REFERENCE_ACTION, out.facts)
            elif isinstance(kind, tuple):
                change.value = require_location(ledger, (kind, change.value), path, out.facts)
            elif kind and (change.value != "" or change.field == "account"):  # A blank names no account to fill or draw on.
                change.value = require_reference(ledger, (kind, change.value), path, REFERENCE_ACTION, out.facts)
    for i, report in enumerate(out.reports):
        report.entity = require_reference(
            ledger, (report.entity_type, report.entity), f"reports[{i}].entity",
            "按 expected 类别用 read_records 查正名或参考候选填写 entity，重交整份。确无该实体不得换成另一实体。", out.facts,
        )


def declaration_agent(instructions: str) -> Agent[TranslationMaterials, Translation]:
    def accept(ctx: RunContext[TranslationMaterials], out: NightDeclaration):
        check_decrees(ctx.deps.ledger, out, ctx.deps.source)
        return prepare(ctx.deps.ledger, out, ctx.deps.source)

    return Agent(
        tools=[read_records],
        name=NightDeclaration.__name__,
        deps_type=TranslationMaterials,
        output_type=PromptedOutput(accept, template=False),
        instructions=[instructions, answer_format(NightDeclaration)],
        retries=1,
    )


async def translate(
    agent: Agent[TranslationMaterials, Translation],
    prompt: str,
    materials: TranslationMaterials,
    model: Model,
) -> Translation | Unhandled:
    inputs = json.dumps(
        {
            "era": materials.court.read.era(),
            "catalogue": materials.court.read.query(materials.identity),
        },
        ensure_ascii=False,
    )
    with capture_run_messages() as messages:
        try:
            return (
                await invoke(
                    agent, prompt,
                    deps=materials, model=model, instructions=inputs,
                )
            ).output
        except UnexpectedModelBehavior as exhausted:
            if not isinstance(exhausted.__cause__, ToolRetryError):
                raise
            last = next(m for m in reversed(messages) if isinstance(m, ModelResponse))
            # The prompted output function is the only ToolRetryError source here; tools raise their own errors.
            retry = exhausted.__cause__.tool_retry
            assert isinstance(retry, RetryFeedbackPart)
            return Unhandled(model_text=last.text or "", failure_point=retry.model_response())
