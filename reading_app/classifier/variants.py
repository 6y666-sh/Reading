"""The experiment ladder: each variant adds exactly ONE thing to the one before it.

That is what lets the evaluation say which change helped. Run them in order and compare.
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Variant:
    name: str
    description: str
    use_system: bool = False  # System and User prompts are separate (v0 puts everything in the user message)
    structured: bool = False  # the answer is forced into a JSON Schema (structured outputs)
    few_shot: bool = False    # worked examples in the system prompt
    rubric: bool = False      # detailed definitions and the severity rubric
    cot: bool = False         # a "reasoning" field that comes first in the answer
    context: bool = False     # known issues that look relevant are injected into the user message
    tools: bool = False       # the model may call tools (function calling) to look things up
    chain: bool = False       # three smaller steps (triage, extract, score) instead of one answer
    dup_hint: bool = False    # the prompt says what to do with a matching known issue (copy its ID into duplicate_of)
    dedupe: bool = False      # a focused extra call decides whether a known issue is the same problem
    multi_rule: bool = False  # several problems in one message: area and severity follow the worst one
    meta_rule: bool = False   # a short message plus the screen in <meta> can be enough to classify
    design_rule: bool = False # a known issue marked [안내 사항] means the app worked as designed: question
    dev_fields: bool = False  # extract the app version and score how complete a bug report is (0-2)
    comp_examples: bool = False  # examples for the boundary between completeness 1 and 2
    scope_rule: bool = False  # requests outside this free app (payments, partnerships) are "other"
    user_view: bool = False   # if it feels broken to the user, it is a bug (even when an app rule caused it)
    answerable_last: bool = False  # the answerable field comes last in the answer (after type, area, severity ...)
    cache: bool = True        # mark the stable prefix for prompt caching


V0 = Variant("v0_baseline", "기준선: 사용자 프롬프트 하나, 글로 JSON을 요청")
V1 = replace(V0, name="v1_system", description="+ System/User 프롬프트 분리", use_system=True)
V2 = replace(V1, name="v2_schema", description="+ 구조화 출력(JSON Schema)", structured=True)
V3 = replace(V2, name="v3_fewshot", description="+ Few-shot 예시", few_shot=True)
V4 = replace(V3, name="v4_rubric", description="+ 분류 기준표와 심각도 루브릭", rubric=True)
V5 = replace(V4, name="v5_cot", description="+ 추론(CoT) 필드", cot=True)
V6 = replace(V5, name="v6_context", description="+ 선별한 맥락(알려진 이슈) 주입", context=True)
V7 = replace(V6, name="v7_chain", description="+ 단계 분해(분류 → 추출 → 점수)", chain=True)
# v8 branches from v6: it swaps the injected context for function calling, so the two can be compared.
V8 = replace(V5, name="v8_tools", description="+ 함수 호출(v6의 주입 대신 도구로 검색)", tools=True)

# v9 and v10 attack one weakness found in the ladder runs: known-issue matching (duplicate_of) was weak.
V9 = replace(V8, name="v9_tools_hint", description="+ v8에 '같은 문제면 ID를 duplicate_of에 적어라' 지시", dup_hint=True)
V10 = replace(V5, name="v10_dedupe", description="+ v5에 중복 판단 전용 호출(후보가 있을 때만)", dedupe=True)

# v11-v13 come from the hard set (data/eval_hard.csv): each adds one rule for one weakness seen there.
V11 = replace(V9, name="v11_multi", description="+ v9에 '문제가 여럿이면 가장 심각한 것 기준' 규칙", multi_rule=True)
V12 = replace(V11, name="v12_meta", description="+ '짧은 글도 화면 정보로 판단' 규칙", meta_rule=True)
V13 = replace(V12, name="v13_design", description="+ '[안내 사항] 이슈면 문의' 규칙", design_rule=True)

# v14 follows the lecture's "development team" task (p65): extract the app version, score report completeness.
# It branches from v12 (the chosen variant), not v13.
V14 = replace(V12, name="v14_devfields", description="+ v12에 앱 버전 추출과 정보 완성도(0~2) 점수", dev_fields=True)

V15 = replace(V14, name="v15_compex", description="+ 정보 완성도 1·2점 경계 예시", comp_examples=True)

# v16 comes from hard2 (labeled by the person): requests outside the app were classified by their surface.
V16 = replace(V15, name="v16_scope", description="+ 앱과 무관한 요청(결제·협업 등)은 기타 규칙", scope_rule=True)

# v17 is the operator's rule from labeling hard2: judge from the user's side, so a rule that blocked them is a bug.
V17 = replace(V16, name="v17_userview", description="+ 사용자 입장에서 막혔으면 버그 (운영자 기준)", user_view=True)

# v18/v19 are a curiosity experiment: take cot back out of v17, then move answerable to the end.
V18 = replace(V17, name="v18_nocot", description="v17에서 추론(CoT) 필드를 뺀 대조군", cot=False)
V19 = replace(V18, name="v19_nocot_alast", description="+ v18에서 answerable을 맨 뒤로", answerable_last=True)

VARIANTS: dict[str, Variant] = {v.name: v for v in (V0, V1, V2, V3, V4, V5, V6, V7, V8, V9, V10, V11, V12, V13, V14, V15, V16, V17, V18, V19)}


def resolve(names: list[str]) -> list[Variant]:
    """Accept full names (v3_fewshot) or short ones (v3)."""
    found = []
    for name in names:
        matches = [v for key, v in VARIANTS.items() if key == name or key.split("_")[0] == name]
        if not matches:
            raise ValueError(f"unknown variant {name!r}; choose from {', '.join(VARIANTS)}")
        found.append(matches[0])
    return found
