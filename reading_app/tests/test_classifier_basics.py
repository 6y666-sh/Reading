import csv
import dataclasses
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from classifier import knowledge, prompts, taxonomy as t  # noqa: E402
from classifier.schemas import Classification, validate_result  # noqa: E402
from classifier.variants import VARIANTS, V5, V8, resolve  # noqa: E402

EVAL_CSV = Path(__file__).resolve().parent.parent / "classifier" / "data" / "eval_set.csv"


# Schemas ---------------------------------------------------------------------------------------


def walk(schema):
    yield schema
    if isinstance(schema, dict):
        for value in schema.values():
            yield from walk(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from walk(item)


def test_every_object_schema_is_strict():
    for build in (t.result_schema, t.triage_schema, t.extract_schema, t.score_schema):
        for with_reasoning in (True, False):
            for node in walk(build(with_reasoning)):
                if isinstance(node, dict) and node.get("type") == "object":
                    assert node["additionalProperties"] is False
                    assert node["required"] == list(node["properties"])


def test_reasoning_comes_first_so_the_model_thinks_before_answering():
    assert next(iter(t.result_schema(True)["properties"])) == "reasoning"
    assert "reasoning" not in t.result_schema(False)["properties"]


def test_no_number_range_keywords_in_schemas():
    # strict structured outputs do not accept minimum / maximum, so severity is an enum
    for node in walk(t.result_schema(True)):
        if isinstance(node, dict):
            assert "minimum" not in node and "maximum" not in node
    assert t.result_schema(False)["properties"]["severity"] == {"enum": [1, 2, 3, 4, 5]}


def test_validation_model_matches_the_json_schema_fields():
    # The model accepts the widest schema (v14's dev fields); the older schema is a subset whose extras default to None.
    schema_fields = set(t.result_schema(True, dev_fields=True)["properties"])
    assert set(Classification.model_fields) == schema_fields
    assert set(Classification.model_fields["extracted"].annotation.model_fields) == set(t.DEV_EXTRACTED_PROPERTIES)
    assert set(t.result_schema(True)["properties"]) == schema_fields - {"completeness"}


def test_dev_fields_schema_allows_completeness_0_to_2_or_null_without_number_ranges():
    schema = t.result_schema(False, dev_fields=True)
    assert schema["properties"]["completeness"] == {"anyOf": [{"enum": [0, 1, 2]}, {"type": "null"}]}
    assert "app_version" in schema["properties"]["extracted"]["properties"]
    assert "completeness" in schema["required"]
    for node in walk(schema):
        if isinstance(node, dict):
            assert "minimum" not in node and "maximum" not in node


def good_result(**over):
    base = {"answerable": True, "missing_info": [], "type": "bug", "area": "memo", "severity": 3, "summary": "x",
            "extracted": dict(t.EMPTY_EXTRACTED), "duplicate_of": None, "suggested_reply": None}
    base.update(over)
    return base


def test_validate_result_accepts_good_and_rejects_bad_values():
    ok, error = validate_result(good_result())
    assert ok and error is None
    for bad in (good_result(type="nope"), good_result(severity=9), good_result(area="x"), {**good_result(), "extra": 1}):
        parsed, reason = validate_result(bad)
        assert parsed is None and reason
    missing = good_result()
    del missing["summary"]
    assert validate_result(missing)[0] is None


# Knowledge base -----------------------------------------------------------------------------------


def test_known_issue_search_finds_the_matching_entry_and_ignores_unrelated_text():
    assert knowledge.search_known_issues("사진이 안 올라가요 3MB예요")[0]["id"] == "KI-001"
    assert knowledge.search_known_issues("초대 코드가 만료됐대요")[0]["id"] == "KI-003"
    assert knowledge.search_known_issues("고양이 사료 추천해 주세요") == []
    assert knowledge.search_known_issues("앱이 안 돼요") == []  # filler words alone must not match


def test_search_is_deterministic():
    first = knowledge.search_known_issues("달력 날짜가 하루 밀려요")
    assert first == knowledge.search_known_issues("달력 날짜가 하루 밀려요")


def test_feature_info_and_tool_runner():
    assert "2MB" in knowledge.get_feature_info("photo")["rules"]
    unknown = knowledge.get_feature_info("nope")
    assert unknown["rules"] is None and "photo" in unknown["available_features"]
    assert json.loads(knowledge.run_tool("get_feature_info", {"feature": "group"}))["feature"] == "group"
    assert "error" in json.loads(knowledge.run_tool("missing_tool", {}))


def test_tools_are_strict_and_have_required_arguments():
    for tool in knowledge.TOOLS:
        assert tool["strict"] is True
        assert tool["input_schema"]["additionalProperties"] is False
        assert tool["input_schema"]["required"] == list(tool["input_schema"]["properties"])


# Variants and prompts ------------------------------------------------------------------------------


def changed_flags(a, b):
    skip = {"name", "description"}
    return [f.name for f in dataclasses.fields(a) if f.name not in skip and getattr(a, f.name) != getattr(b, f.name)]


def test_each_variant_changes_exactly_one_thing_from_the_one_before():
    names = list(VARIANTS)
    for previous, current in zip(names[:7], names[1:8]):  # v0 -> v7 is a straight ladder
        assert len(changed_flags(VARIANTS[previous], VARIANTS[current])) == 1, (previous, current)
    assert changed_flags(V5, V8) == ["tools"]  # v8 branches from v5 and swaps in tools
    assert changed_flags(V8, VARIANTS["v9_tools_hint"]) == ["dup_hint"]  # v9 only adds the duplicate instruction to v8
    assert changed_flags(V5, VARIANTS["v10_dedupe"]) == ["dedupe"]       # v10 only adds the focused duplicate check to v5


def test_resolve_accepts_short_and_full_names():
    assert [v.name for v in resolve(["v3", "v5_cot"])] == ["v3_fewshot", "v5_cot"]


def test_system_prompt_cannot_depend_on_the_message_so_it_can_be_cached():
    import inspect

    # It takes only the variant: there is no way for a message to leak in and break the cached prefix.
    assert list(inspect.signature(prompts.system_prompt).parameters) == ["v"]
    for v in VARIANTS.values():
        if v.use_system:
            assert prompts.system_prompt(v) == prompts.system_prompt(v)


def test_the_message_and_context_only_appear_in_the_user_prompt():
    v = VARIANTS["v6_context"]
    text = "사진이 안 올라가요 업로드 실패"
    user = prompts.user_prompt(v, text, "화면: 마이")
    assert text in user and "<meta>화면: 마이</meta>" in user and "KI-001" in user
    assert text not in prompts.system_prompt(v)
    assert user.index("참고 정보") < user.index("<message>")  # context before the message


def test_variants_add_the_expected_prompt_parts():
    assert "# 예시" not in prompts.system_prompt(VARIANTS["v2_schema"])
    assert "# 예시" in prompts.system_prompt(VARIANTS["v3_fewshot"])
    assert "심각도 루브릭" not in prompts.system_prompt(VARIANTS["v3_fewshot"])
    assert "심각도 루브릭" in prompts.system_prompt(VARIANTS["v4_rubric"])
    assert "영역(area) 정의" in prompts.system_prompt(VARIANTS["v4_rubric"])
    assert "영역(area) 정의" not in prompts.system_prompt(VARIANTS["v3_fewshot"])
    assert '"reasoning"' not in prompts.system_prompt(VARIANTS["v4_rubric"])
    assert '"reasoning"' in prompts.system_prompt(VARIANTS["v5_cot"])
    assert "출력 형식" in prompts.system_prompt(VARIANTS["v1_system"])      # no schema yet: format asked in words
    assert "출력 형식" not in prompts.system_prompt(VARIANTS["v2_schema"])  # the schema does it now
    assert "도구" in prompts.system_prompt(VARIANTS["v8_tools"])


def test_baseline_has_no_system_prompt_and_still_contains_the_task():
    v = VARIANTS["v0_baseline"]
    assert not v.use_system
    text = prompts.baseline_prompt(v, "안 돼요", "")
    assert "<message>" in text and "type" in text and "JSON" in text


def test_prompt_injection_defence_is_in_the_system_prompt():
    assert "무시하라" in prompts.SAFETY and "데이터" in prompts.SAFETY
    assert prompts.SAFETY in prompts.system_prompt(VARIANTS["v1_system"])


def test_chain_steps_get_only_what_they_need():
    v = VARIANTS["v7_chain"]
    triage, extract, score = (prompts.chain_system(s, v) for s in ("triage", "extract", "score"))
    assert "이번 단계: 분류" in triage and "이번 단계: 추출" in extract and "이번 단계: 점수" in score
    assert "심각도 루브릭" in score and "심각도 루브릭" not in triage
    user = prompts.chain_user("score", v, "msg", "", {"type": "bug", "area": "memo", "severity": 9})
    assert '"type": "bug"' in user and "severity" not in user.split("<앞 단계 결과>")[1]  # earlier result passed as data


# Data ------------------------------------------------------------------------------------------------


def eval_rows():
    with EVAL_CSV.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_eval_set_is_well_formed():
    rows = eval_rows()
    assert len(rows) >= 80
    assert len({r["id"] for r in rows}) == len(rows)
    for r in rows:
        assert r["split"] in ("dev", "test")
        assert r["gold_answerable"] in ("0", "1")
        if r["gold_answerable"] == "1":
            assert r["gold_type"] in t.TYPES and r["gold_area"] in t.AREAS and 1 <= int(r["gold_severity"]) <= 5
        else:
            assert not r["gold_type"] and not r["gold_severity"]
        if r["gold_type"] == "report":
            assert r["gold_report_reason"] in t.REPORT_REASONS
        if r["gold_duplicate_of"]:
            assert r["gold_duplicate_of"] in {i["id"] for i in knowledge.load_kb()["known_issues"]}


def test_eval_set_covers_every_type_in_both_splits():
    rows = eval_rows()
    for split in ("dev", "test"):
        types = {r["gold_type"] or "unanswerable" for r in rows if r["split"] == split}
        assert types == set(t.TYPES) | {"unanswerable"}


def test_few_shot_examples_never_appear_in_the_eval_set():
    shots = {e["text"] for e in prompts.load_few_shot()}
    assert not shots & {r["text"] for r in eval_rows()}


def test_every_few_shot_example_has_a_valid_answer():
    for example in prompts.load_few_shot():
        parsed, reason = validate_result(example["output"])
        assert parsed is not None, (example["text"], reason)


def test_duplicate_rule_is_only_in_the_variants_that_ask_for_it():
    assert "알려진 이슈와 같은 문제일 때" in prompts.system_prompt(VARIANTS["v9_tools_hint"])
    assert "알려진 이슈와 같은 문제일 때" not in prompts.system_prompt(VARIANTS["v8_tools"])
    # v10 keeps v5's prompt exactly: only an extra call is added, so classification itself cannot change
    assert prompts.system_prompt(VARIANTS["v10_dedupe"]) == prompts.system_prompt(VARIANTS["v5_cot"])


def test_dedupe_prompt_lists_the_candidates_and_forbids_guessing():
    candidates = knowledge.search_known_issues("사진이 안 올라가요 3MB예요")
    user = prompts.dedupe_user("사진이 안 올라가요 3MB예요", "화면: 마이", candidates)
    assert "KI-001" in user and "<후보 이슈>" in user and "<meta>화면: 마이</meta>" in user
    system = prompts.dedupe_system()
    assert "null" in system and "틀린 ID" in system and "이번 단계: 중복 판단" in system


def test_eval_set_has_enough_duplicate_cases_in_each_split():
    rows = eval_rows()
    for split in ("dev", "test"):
        part = [r for r in rows if r["split"] == split]
        assert sum(1 for r in part if r["gold_duplicate_of"]) >= 8
        assert sum(1 for r in part if "dup_negative" in r["tags"]) >= 3       # look-alikes that must NOT be linked
    for r in rows:
        if "dup_negative" in r["tags"]:
            assert not r["gold_duplicate_of"]


def test_hard_set_rules_are_added_one_per_variant_and_leave_v9_unchanged():
    from classifier import prompts
    from classifier.variants import VARIANTS

    rules = (prompts.MULTI_RULE, prompts.META_RULE, prompts.DESIGN_RULE)
    v9 = prompts.system_prompt(VARIANTS["v9_tools_hint"])
    assert not any(rule in v9 for rule in rules)
    previous = v9
    for name, rule in zip(("v11_multi", "v12_meta", "v13_design"), rules):
        current = prompts.system_prompt(VARIANTS[name])
        assert rule in current and rule not in previous
        assert current.replace("\n\n" + rule, "") == previous  # exactly one block more than the step before
        previous = current


def test_rule_examples_are_not_copied_from_the_hard_set():
    import csv
    from pathlib import Path

    from classifier import prompts

    path = Path(prompts.__file__).resolve().parent / "data" / "eval_hard.csv"
    texts = [r["text"] for r in csv.DictReader(path.open(encoding="utf-8-sig"))]
    for rule in (prompts.MULTI_RULE, prompts.META_RULE, prompts.DESIGN_RULE):
        assert not any(text in rule for text in texts)


def test_v14_adds_dev_fields_to_prompt_and_examples_but_v12_is_unchanged():
    from classifier import prompts
    from classifier.variants import VARIANTS

    v12 = prompts.system_prompt(VARIANTS["v12_meta"])
    v14 = prompts.system_prompt(VARIANTS["v14_devfields"])
    for block in (prompts.DEV_FIELDS, prompts.COMPLETENESS_RUBRIC):
        assert block in v14 and block not in v12
    assert '"completeness"' in v14 and '"completeness"' not in v12
    assert '"app_version"' in v14 and '"app_version"' not in v12


def test_every_few_shot_example_has_valid_dev_fields():
    from classifier import prompts

    for ex in prompts.load_few_shot():
        dev = ex["dev"]
        out = prompts._example_output(ex, False, dev_fields=True)
        parsed, err = validate_result(out)
        assert parsed is not None, err
        assert (dev["completeness"] is not None) == (ex["output"]["type"] == "bug" and ex["output"]["answerable"])


def test_v15_adds_only_the_completeness_examples_to_v14():
    from classifier import prompts
    from classifier.variants import VARIANTS

    v14 = prompts.system_prompt(VARIANTS["v14_devfields"])
    v15 = prompts.system_prompt(VARIANTS["v15_compex"])
    assert prompts.COMPLETENESS_EXAMPLES not in v14
    assert v15.replace("\n\n" + prompts.COMPLETENESS_EXAMPLES, "") == v14


def test_completeness_examples_are_not_copied_from_any_eval_set():
    import csv
    import re

    from classifier import prompts

    data = Path(prompts.__file__).resolve().parent / "data"
    texts = [r["text"] for name in ("eval_set.csv", "eval_hard.csv")
             for r in csv.DictReader((data / name).open(encoding="utf-8-sig"))]
    examples = re.findall(r'"([^"]+)"', prompts.COMPLETENESS_EXAMPLES)
    assert len(examples) == 4
    for example in examples:
        assert not any(example in text or text in example for text in texts)


def test_v16_adds_only_the_scope_rule_to_v15():
    from classifier import prompts
    from classifier.variants import VARIANTS

    v15 = prompts.system_prompt(VARIANTS["v15_compex"])
    v16 = prompts.system_prompt(VARIANTS["v16_scope"])
    assert prompts.SCOPE_RULE not in v15
    assert v16.replace("\n\n" + prompts.SCOPE_RULE, "") == v15


def test_scope_rule_examples_are_not_copied_from_any_eval_set():
    import csv
    import re

    from classifier import prompts

    data = Path(prompts.__file__).resolve().parent / "data"
    texts = [r["text"] for name in ("eval_set.csv", "eval_hard.csv", "eval_hard2.csv") if (data / name).exists()
             for r in csv.DictReader((data / name).open(encoding="utf-8-sig"))]
    from classifier import labeling
    texts += [i["text"] for i in labeling.load_source()]
    examples = re.findall(r'"([^"]+)"', prompts.SCOPE_RULE)
    assert len(examples) == 4  # the 3 examples and the quoted wish
    for example in examples:
        # very short messages ("안 돼요") naturally appear inside longer sentences, so they only count if equal
        assert not any(example in text or (len(text) >= 8 and text in example) for text in texts), example


def test_v17_changes_only_the_question_row_the_user_view_rule_and_one_example():
    from classifier import prompts
    from classifier.variants import VARIANTS

    v16 = prompts.system_prompt(VARIANTS["v16_scope"])
    v17 = prompts.system_prompt(VARIANTS["v17_userview"])
    assert prompts.QUESTION_ROW in v16 and prompts.QUESTION_ROW not in v17
    assert prompts.QUESTION_ROW_USER_VIEW in v17 and prompts.USER_VIEW_RULE in v17
    assert prompts.USER_VIEW_RULE not in v16
    # older variants keep the example exactly as they were measured with
    assert '"type": "question", "area": "photo"' in v16
    assert '"type": "bug", "area": "photo", "severity": 2' in v17


def test_user_view_example_still_validates():
    from classifier import prompts

    ex = prompts.load_few_shot()[2]
    out = prompts._example_output(ex, True, dev_fields=True, user_view=True)
    parsed, err = validate_result(out)
    assert parsed is not None, err
    assert (parsed.type, parsed.severity, parsed.completeness, parsed.duplicate_of) == ("bug", 2, 2, "KI-001")
