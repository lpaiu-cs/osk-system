# Windows 네이티브 명령과 Git Bash 경계

Git Bash/MSYS는 네이티브 Windows 프로그램을 실행하기 **전에** `/...`처럼 보이는 인자를
Windows 경로로 변환한다. 따옴표만으로는 이 변환이 막히지 않는다. 공식 설명은
[MSYS2의 경로 변환 문서](https://www.msys2.org/docs/filesystem-paths/#process-arguments)에 있다.

예를 들어 Git Bash에서 `gh api -X PATCH /repos/...`처럼 선행 `/`를 붙이면
`/repos/...`가 `C:/Program Files/Git/repos/...`로 변환되어 실패한다.

## 공통 실행 규칙

<!-- native-boundary:start -->
## Windows native command boundary

- Windows 네이티브 도구는 가능하면 PowerShell에서 실행한다.
- Git Bash에서 `gh api`의 endpoint는 `repos/...`처럼 선행 `/` 없이 쓴다.
- 리터럴 `/...` 인자를 네이티브 도구에 넘겨야 할 때는 해당 명령에 한해 `MSYS2_ARG_CONV_EXCL='*'`를 접두로 붙이고, 로컬 파일 경로는 `C:/...` 또는 상대경로로 명시한다. `MSYS2_ARG_CONV_EXCL`을 전역으로 설정하지 않는다.
- 쓰기·배포·변경 후 검증에서는 성공을 판정하기 전에 `>/dev/null`, `| tail` 등으로 stdout·stderr를 버리거나 자르지 않는다. 파이프라인이 필요하면 `set -o pipefail`과 전체 출력 보존을 함께 사용한다.
- 셸로 수행한 쓰기 명령은 종료코드와 응답을 확인한 뒤 같은 대상을 다시 읽어 의도한 본문·해시와 비교한다. 큰 GitHub 본문은 `--input request.json` 또는 `-F body=@body.md`로 전달한다.
- OSK의 MCP 쓰기(`create_node`·`update_node`)는 확인하려고 다시 읽지 않는다. 응답의 `new_hash`가 엔진이 저장한 바이트의 해시이고, 저장하지 못하면 응답 대신 오류가 온다. 응답을 받지 못했을 때만 `read_node(view=…)`로 확인한다.
<!-- native-boundary:end -->

`MSYS2_ARG_CONV_EXCL`을 전역으로 설정하면 네이티브 도구에 넘기던 로컬 `/c/...`
경로까지 변환되지 않을 수 있다. 호출별로 적용하고 로컬 경로와 대상 인자를
구분하는 편을 권한다. OSK 노드 변경은 계속 MCP로 한다.

## 호출 예시

```bash
# Git Bash: 읽기 예시. endpoint에는 선행 /가 없다.
gh api --method GET repos/OWNER/REPO/issues/comments/COMMENT_ID

# 리터럴 /... 인자가 필요한 네이티브 명령은 호출 단위로만 변환을 끈다.
MSYS2_ARG_CONV_EXCL='*' native-tool --remote-path /remote/target C:/local/file.txt
```

OSK의 MCP 쓰기는 셸 쓰기 후 재확인의 예외다. 엔진은 임시 파일을 쓰고 원자 교체를 마친
뒤에만 응답하고, 그 바이트의 해시를 `new_hash`로 돌려준다(`core.atomic_write`). 따라서
방금 쓴 노드를 확인하려고 `read_node`로 다시 읽지 않는다. 연결이 끊겨 응답을 받지
못했을 때만 `read_node(view=…)`로 판본을 확인한다.

## 재현 검사

저장소 루트의 `.venv`로 Git Bash → 네이티브 Python의 실제 `argv` 변환 경계를 검사할 수 있다.

```powershell
.venv\Scripts\python.exe -B _governance/_engine/tests/test_windows_shell.py
```

네트워크·vault에는 쓰지 않으며, Git Bash가 없으면 명시적으로 SKIP한다. 별도 위치는
`--bash`로 지정한다.
