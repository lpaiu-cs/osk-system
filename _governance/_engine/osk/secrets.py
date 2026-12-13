"""osk.secrets — 비밀값 정규식 필터.

구현 근거: 시행령 §2 3항(고위험 정형 패턴만, 그 밖의 마스킹 없음),
Mechanism §9(패턴 14종·Python re·양성/음성 fixture와 함께 활성화).
"""
from __future__ import annotations
import re

# 이 표는 **Mechanism §9 1항의 사본**이다 — 조문이 필터의 정본이고, 둘이
# 같은지는 검증기가 대조한다(`validate.declared_secret_patterns`). 여기만
# 고치면 규범과 갈리고, 갈렸다는 사실을 아무도 알려 주지 않는다.
#
# 경계가 `\b`가 아닌 이유: 유니코드 `\w`는 한글도 단어문자로 보므로
# `ghp_…를`·`AKIA…이다` 사이에 경계가 서지 않아 **한국어 전사에서 가장 흔한
# 형태를 통째로 놓쳤다**(실측). ASCII 단어문자로만 경계를 판정하면 그 자리가
# 닫히고 영문 문맥의 판정은 그대로다.
PATTERNS = {
    "pem-private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
    "aws-access-key": r"(?<![A-Za-z0-9_])AKIA[0-9A-Z]{16}(?![A-Za-z0-9_])",
    "aws-secret-access-key": r'''(?<![A-Za-z0-9_])['"]?(?i:aws_secret_access_key)['"]?\s*[:=]\s*['"]?[A-Za-z0-9/+=]{40}(?![A-Za-z0-9_/+=])['"]?''',
    "github-token": r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{36,}(?![A-Za-z0-9_])",
    "github-pat": r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{36,}(?![A-Za-z0-9_])",
    "gitlab-pat": r"(?<![A-Za-z0-9_])glpat-[A-Za-z0-9_\-]{20,}(?![A-Za-z0-9_])",
    "openai-style-key": r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{20,}(?![A-Za-z0-9_])",
    "stripe-live-key": r"(?<![A-Za-z0-9_])[sr]k_live_[A-Za-z0-9]{20,}(?![A-Za-z0-9_])",
    "slack-token": r"(?<![A-Za-z0-9_])xox[baprse]-[A-Za-z0-9\-]{10,}(?![A-Za-z0-9_])",
    "slack-app-token": r"(?<![A-Za-z0-9_])xapp-[A-Za-z0-9\-]{10,}(?![A-Za-z0-9_])",
    "google-api-key": r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_\-]{35}(?![A-Za-z0-9_])",
    "huggingface-token": r"(?<![A-Za-z0-9_])hf_[A-Za-z]{34}(?![A-Za-z0-9_])",
    "npm-token": r"(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{36}(?![A-Za-z0-9_])",
    "bearer-header": r"Authorization:\s*Bearer\s+[A-Za-z0-9_\-.~+/]+=*",
}
_COMPILED = {k: re.compile(v) for k, v in PATTERNS.items()}


def filter_text(text: str) -> tuple[str, list[str]]:
    hits = []
    for name, rx in _COMPILED.items():
        text, n = rx.subn(f"[FILTERED:{name}]", text)
        if n:
            hits += [name] * n
    return text, hits


def boundary_hits(prefix: str, suffix: str) -> list[str]:
    """기존 불변 접두부와 새로 잇는 구간의 경계에 걸치는 패턴 이름 목록(Mechanism §9 4항)."""
    if not prefix or not suffix:
        return []
    split = len(prefix)
    combined = prefix + suffix
    hits = []
    for name, rx in _COMPILED.items():
        for m in rx.finditer(combined):
            if m.start() < split < m.end():
                hits.append(name)
                break
    return hits


# ── fixture (Mechanism §9 2항 — 활성화 요건) ──────────────────────────
# 모든 양성 fixture는 문자열 조합으로 쓴다 — 완성 리터럴이 소스에 남으면
# `_governance` 보호영역 승인 사본(`_ledger/approved/objects/<2>/<62>`)이
# 자기 비밀값 필터에 걸려 릴리스·CI를 막는다(#496·#497).
POSITIVE = {
    "pem-private-key": "-----BEGIN " + "RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
    "aws-access-key": "key=" + "AKIA" + "IOSFODNN7EXAMPLE",
    "aws-secret-access-key": '{"aws_secret_access_key": "' + "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + 'EXAMPLEKEY"}',
    "github-token": "ghp_" + "a" * 36,
    "github-pat": "github_pat_" + "a" * 22 + "_" + "b" * 59,
    "gitlab-pat": "glpat-" + "a" * 20,
    "openai-style-key": "sk-" + "a" * 24,
    "stripe-live-key": "sk_live_" + "a" * 24,
    "slack-token": "xoxe-1-" + "a" * 16,
    "slack-app-token": "xapp-1-" + "A0123456789" + "-1234567890-" + "a" * 16,
    "google-api-key": "AIza" + "a" * 35,
    "huggingface-token": "hf_" + "a" * 34,
    "npm-token": "npm_" + "a" * 36,
    "bearer-header": "Authorization: " + "Bearer abc.def-ghi",
}
# 비ASCII가 **직결된** 양성 — Mechanism §9 2항이 요구하는 사례다. 구판 fixture는
# 전부 ASCII 문맥이라 `\b`의 미탐을 통과시켰고, 그래서 그 결함이 조문·코드
# 양쪽에 오래 남았다. 조사가 붙는 순간 걸러지지 않는 것이 실사용의 다수다.
POSITIVE_ATTACHED = {
    "aws-access-key": "키 " + "AKIA" + "IOSFODNN7EXAMPLE" + "이다",
    "aws-secret-access-key": "값 AWS_SECRET_ACCESS_KEY=" + "a" * 40 + "이다",
    "github-token": "토큰 ghp_" + "a" * 36 + "를 썼다",
    "github-pat": "세분화 토큰 github_pat_" + "a" * 22 + "_" + "b" * 59 + "가 남았다",
    "gitlab-pat": "토큰 glpat-" + "a" * 20 + "을 넣었다",
    "openai-style-key": "sk-ant-api03-" + "x" * 24 + "가 새었다",
    "stripe-live-key": "키 rk_live_" + "a" * 24 + "로 호출했다",
    "slack-token": "xoxb-" + "1234567890-abc와 함께",
    "slack-app-token": "앱 토큰 xapp-1-" + "A0123456789" + "-abc와 연결",
    "google-api-key": "AIza" + "b" * 35 + "로 불렀다",
    "huggingface-token": "토큰 hf_" + "a" * 34 + "를 줬다",
    "npm-token": "토큰 npm_" + "a" * 36 + "을 썼다",
}
NEGATIVE = [
    "일반 문장에는 아무 일도 없다",
    "ask-me-anything 스레드",             # sk- 오탐 방지
    "AKIA 뒤가 짧으면 AKIA1234 매치 없음",
    "ghp_short",
    "github_pat_short",
    "glpat-short",
    "pk_live_" + "a" * 24,                 # Stripe publishable key는 비밀값이 아니다
    "sk_test_" + "a" * 24,                 # Stripe test key는 실사용 키가 아니다
    "hf_model_config_with_underscores_and_long_name",
    "hf_" + "a" * 35,                      # 표준 34자 영문 초과
    "npm_package_config_very_long_variable_name",
    "npm_" + "a" * 35,                     # 표준 36자 미만
    "npm_" + "a" * 37,                     # 표준 36자 초과
    "aws_secret_access_key=${AWS_SECRET_ACCESS_KEY}",
    'aws_secret_access_key=""',
    "aws_secret_access_key=" + "a" * 41,   # 표준 40자 초과
    '{"not_aws_secret_access_key": "' + "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + 'EXAMPLEKEY"}',
    "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + "." + "c" * 20,  # 일반 JWT는 자동 치환 제외
    "Authorization: Basic abc",
    # ASCII 단어문자가 앞뒤에 붙으면 여전히 토큰이 아니다 — 경계를 넓힌 것이
    # 아니라 **비ASCII만** 경계로 인정한 것임을 이 둘이 고정한다(앞은 lookbehind,
    # 뒤는 lookahead. 길이가 고정인 aws 키라야 뒤쪽이 실제로 시험된다 —
    # `{36,}` 같은 열린 길이는 뒤에 붙은 ASCII를 그냥 삼켜 정당한 토큰이 된다).
    "NOT" + "AKIA" + "IOSFODNN7EXAMPLE",
    "AKIA" + "IOSFODNN7EXAMPLE" + "X",
    "NOT" + "github_pat_" + "a" * 36,
    "NOT" + "sk_live_" + "a" * 24,
]


def self_test() -> list[str]:
    errs = []
    # **등재 요건 자체를 먼저 본다** (§9 2항 — "각 패턴은 양성·음성 fixture와
    # 함께 검증기에 등재한 뒤 활성화한다"). fixture는 있으면 좋은 것이 아니라
    # 활성화의 조건인데, 빠진 자리는 조용히 생긴다 — 그 패턴은 시험되지 않은
    # 채 필터에만 남는다. 경계에 기대는 패턴은 **직결 양성**도 요건이다(그것이
    # 없어서 `\b`의 미탐이 오래 살아남았다).
    for name, pat in PATTERNS.items():
        if name not in POSITIVE:
            errs.append(f"Missing positive test fixture: {name} (§9(2))")
        if "(?![A-Za-z0-9_" in pat and name not in POSITIVE_ATTACHED:
            errs.append(f"Missing positive test fixture with adjacent non-ASCII text: {name} (§9(2))")
    for label, table in (("Positive sample", POSITIVE), ("Positive sample with adjacent non-ASCII text", POSITIVE_ATTACHED)):
        for name, sample in table.items():
            out, hits = filter_text(sample)
            if name not in hits:
                errs.append(f"{label} not detected: {name}")
            if sample == out:
                errs.append(f"{label} not redacted: {name}")
    for sample in NEGATIVE:
        out, hits = filter_text(sample)
        if hits:
            errs.append(f"False positive on negative sample: {sample!r} → {hits}")
    return errs
