"""osk.naming — 제목이 곧 파일명일 때의 이름 규칙.

구현 근거: Mechanism §2 3항(파일명은 제목이다)·§9 5항(기록 이름은 노드 제목과 같은 이식성 규칙을 받는다).
노드 제목, 군집 이름, 인용 기록 이름이 같은 규칙을 쓴다. 파일을 고치지 않는다 — 판정만 한다.
"""
from __future__ import annotations

import os
import unicodedata
from pathlib import Path, PurePath

from .errors import WriteError

# 제목은 곧 파일명이다. 인스턴스가 여러 기기에서 같은 트리를 git으로 공유하면,
# **한쪽에서만 만들 수 있는 이름**은 다른 쪽의 체크아웃을 통째로 막는다 — 콜론이
# 든 노드 하나 때문에 Windows에서 `git reset --hard origin/main`이 그 파일 하나가
# 아니라 **전량** `invalid path`로 실패한 사례가 있다. 소비자 쪽에서 우회하지 않고,
# 이름이 만들어지는 이 자리에서 막는다.
_BAD_TITLE_CHARS = '<>:"|?*\\/'
# MS "Naming Files, Paths, and Namespaces"의 열거 + CreateFile "Consoles"가
# 콘솔 장치로 지정하는 `CONIN$`·`CONOUT$`. COM0·LPT0은 어느 쪽에도 없어 넣지 않는다.
# 위첨자 ¹²³은 Windows가 **숫자로 읽어** COM#·LPT#로 취급한다는 문서 근거로 넣었다.
#
# 실측(Windows 11 + git 2.x): `CON.md`·`NUL.md`·`COM1.md`·`CONIN$.md`는 디스크에는
# 만들어져도 `git add`가 `No such file or directory`로 실패하며, **그 하나가 add
# 전체를 rc=128로 중단시킨다** — 콜론 사고와 같은 폭발 반경이다. `COM0.md`와
# `LPT¹.md`는 이 조합에서는 통과했다(위첨자 차단은 문서 근거의 예방적 조치다).
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                 *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10)),
                 "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"}

# 파일명 한 구성요소의 상한. ext4는 255 **바이트**, NTFS는 255 **문자**라 단위가
# 다르다 — 한글 제목은 문자 수로는 여유로워도 UTF-8 바이트로는 넘칠 수 있다
# (한글 85자 + `.md` = 258바이트). 표면 스키마의 `max_length=120`은 문자 단위라
# 이 제약을 표현하지 못한다.
MAX_FILENAME_BYTES = 255

# 아래 둘은 파일명으로는 멀쩡하지만 **이 체계 자신의 Link 문법**을 깬다. 본문
# Link 파서가 `\[\[([^\]#|]+)`이라 `#`·`]`·`|`에서 대상명이 잘린다 — 그런 제목의
# 노드는 만들어지긴 해도 **아무도 링크로 가리킬 수 없다**(실측: `[[PR#1 판정]]`
# → 대상 `PR`). `|`는 위 파일명 집합이 이미 막으므로 여기서는 나머지 둘이다.
_LINK_BREAKING_CHARS = "#]"


def _reserved_device(name: str) -> bool:
    return name.split(".", 1)[0].rstrip(" ").upper() in _WIN_RESERVED


def _components(path: str):
    parts = path.split("/")
    for i, name in enumerate(parts, 1):
        prefix = "/".join(parts[:i])
        yield portable_name_key(prefix), (prefix, i < len(parts)), name


def portable_path_error(paths: set[str]) -> str | None:
    """Check Git tree entries, including directory aliases and file/directory conflicts.

    Ordinary Git filenames may contain link delimiters or start with a dot.
    Never translate a literal POSIX backslash into a directory separator.
    """
    seen = {}
    for path in sorted(paths):
        for key, entry, name in _components(path):
            previous = seen.get(key)
            if previous:
                if previous != entry:
                    return f"paths collide on another device ({previous[0]!r}, {path!r})"
                continue
            seen[key] = entry
            if (_reserved_device(name) or name.endswith((".", " "))
                    or any(c in _BAD_TITLE_CHARS or ord(c) < 32 for c in name)):
                return f"Windows cannot use {path!r}"
    return None


def repair_path_error(paths: set[str], base: set[str], retiring: set[str]) -> str | None:
    """Exempt only unchanged old names removed by the other peer.

    A newly introduced alias can still overwrite an old file during checkout,
    even if that old file will be removed by the subsequent replay.
    """
    if error := portable_path_error(paths - retiring):
        return error
    added = {key: entry for path in paths - base for key, entry, _ in _components(path)}
    for path in sorted(retiring):
        for key, entry, _ in _components(path):
            if key in added and added[key] != entry:
                return f"paths collide on another device ({added[key][0]!r}, {path!r})"
    return None


def title_errors(title: str) -> list[str]:
    """제목이 동기화 대상 **모든** 기기에서 파일명이 될 수 있는가.

    검사 대상은 **원본 문자열**이다. 여기서 `strip()`을 하면 검사 대상이 실제로
    파일명이 되는 문자열(`dest_dir / f"{title}.md"`)과 갈라져, 후행 공백과 양끝
    제어문자가 검사를 통과한 뒤 파일명에 그대로 들어간다 — 검사는 `foo`를 보고
    파일은 `foo .md`가 된다."""
    t = title or ""
    if not t.strip():
        return ["Invalid title: empty"]
    errs = []
    if t != t.strip():
        errs.append("Titles cannot start or end with whitespace — the title becomes the filename, and "
                    "Windows silently trims trailing spaces")
    bad = sorted({c for c in t if c in _BAD_TITLE_CHARS})
    if bad:
        errs.append(
            f"Invalid characters in title: {' '.join(bad)} — titles are used directly as filenames, so "
            "Windows cannot create this file and the entire checkout on that device will fail (use `·` for `/` "
            "and `_` for `:`)")
    breaking = sorted({c for c in t if c in _LINK_BREAKING_CHARS})
    if breaking:
        errs.append(
            f"Invalid characters in title: {' '.join(breaking)} — these characters are valid in filenames, "
            "but the body Link parser treats them as delimiters in `[[title#heading]]` and `[[title|alias]]`. "
            "It stops reading the target name there, so no link can point to a node with this title")
    if any(ord(c) < 32 or c in "\x85\u2028\u2029" for c in t):
        errs.append("Control characters and line separators are not allowed in titles")
    if t.startswith("."):
        errs.append(f"Titles cannot start with `.`: {title!r}")
    if t.endswith((".", " ")):
        errs.append("Titles cannot end with `.` or a space — Windows trims trailing dots and spaces")
    # Windows의 DOS 장치명 판정은 장치명 뒤의 **공백을 무시**하고 그다음 `.`을 본다
    # — `COM1 .foo`도 장치명으로 해석된다(실측: 그 이름은 git add가 실패한다).
    if _reserved_device(t):
        errs.append(f"Windows reserves this device name, so it cannot be used as a filename: {t}")
    n = len(f"{t}.md".encode("utf-8"))
    if n > MAX_FILENAME_BYTES:
        errs.append(
            f"Title too long — the UTF-8 filename, including `.md`, is {n} bytes long (limit: "
            f"{MAX_FILENAME_BYTES} bytes). ext4 measures filename length in **bytes**, so Linux devices "
            "cannot create this file (each Hangul character takes 3 bytes)")
    return errs


def nfc(text: str) -> str:
    """Compare canonically equivalent text without folding case or changing stored paths."""
    return unicodedata.normalize("NFC", text)


def portable_name_key(name: str) -> str:
    """**모든** 기기에서 같은 경로가 되는지 판정하는 파일명 동일성 키.

    NTFS·APFS는 대소문자를 구별하지 않고, macOS는 한글을 NFD로 저장하기도 한다.
    그래서 `path.exists()`처럼 **현재 OS에게** 물으면 Linux에서 `Example.md`와
    `example.md`가 둘 다 만들어지고, 그 트리를 Windows·macOS에서 체크아웃할 때
    두 경로가 충돌한다 — 한쪽만 워킹트리에 남는다.

    `contract.target_stem`은 링크 대상 해소용 키라서 여기 쓰지 않는다. 그쪽을
    접으면 Link가 대소문자를 무시하게 되는데, 그것은 다른 계약이다."""
    return nfc(name).casefold()


def _is_dir(entry: os.DirEntry) -> bool:
    """`Path.is_dir`처럼 링크를 따라가고, 물을 수 없으면 디렉터리가 아니다."""
    try:
        return entry.is_dir()
    except OSError:
        return False


class Listing:
    """디렉터리 하나를 **한 번** 읽어 이식성 키로 묶는다 — 이름을 여럿 물어도 다시 훑지 않는다.

    판정은 읽은 시점의 스냅숏이다. 쓰기 직전의 검사는 `name_collision`으로 그때 새로 읽고,
    읽기 하나가 같은 디렉터리의 여러 이름을 물을 때만 이것을 들고 다닌다(`raw.Records`).
    항목의 디렉터리 여부는 `scandir`이 이미 받아 온 것을 쓴다 — 항목마다 `stat`하지 않는다."""

    def __init__(self, dest_dir: Path):
        self.dest_dir = dest_dir
        try:
            with os.scandir(dest_dir) as it:
                entries = list(it)
        except OSError:
            entries = []     # `Path.glob`과 같다 — 없거나 못 읽는 디렉터리에는 항목이 없다
        self._entries = [(e.name, _is_dir(e)) for e in entries]
        self._keys: dict[str | None, dict[str, list[str]]] = {}

    def collision(self, stem: str, suffix: str | None = ".md", *, unique: bool = False) -> str | None:
        """`name_collision`과 같은 판정 — `suffix`가 None이면 디렉터리, 아니면 그 확장자의 파일."""
        keys = self._keys.get(suffix)
        if keys is None:
            keys = self._keys[suffix] = {}
            for name, is_dir in self._entries:
                if suffix is None:
                    if is_dir:
                        keys.setdefault(portable_name_key(name), []).append(name)
                elif PurePath(name).suffix.lower() == suffix:
                    keys.setdefault(portable_name_key(PurePath(name).stem), []).append(name)
        hits = keys.get(portable_name_key(stem), [])
        if unique and len(hits) > 1:
            raise WriteError("Names collide across filesystems — cannot determine which entry is canonical: "
                             f"{self.dest_dir / stem}")
        return hits[0] if hits else None


def name_collision(dest_dir: Path, stem: str, suffix: str | None = ".md", *, unique: bool = False) -> str | None:
    """같은 군집에 이식성 기준으로 충돌하는 파일이 있으면 그 이름을 돌려준다.
    같은 이름 자신도 걸리므로 기존 존재 검사를 겸한다. 부를 때마다 디렉터리를 새로 읽는다."""
    return Listing(dest_dir).collision(stem, suffix, unique=unique)
