# daybrief

연구자용 개인 일일 브리핑 에이전트. 관심 분야 저널 신규 논문, 소속 기관 공지, 지역 지원사업 공고를
매일 수집하고 LLM으로 본인 연구 기준 필터링·요약해서 보여줍니다.

> 개발 중 (0단계 프로필 → 1단계 논문·공지 다이제스트 실사용 튜닝 → 3단계 바탕화면 HTML까지 동작). 설계는 [DESIGN.md](DESIGN.md).

## 구조
- **이 레포 (공개)**: 엔진. 수정·기여는 여기로.
- **본인 private 레포**: `profile.yaml`, `journals.yaml`, 수집 결과. 엔진을 의존성으로 설치해서 씀.

## 빠른 시작
```bash
pip install "daybrief[anthropic,profile] @ git+https://github.com/cjg123323/daybrief"
# private 레포에서
cp <engine>/examples/profile.example.yaml profile.yaml
daybrief init-profile --roots <연구 폴더> --preview      # LLM에 보낼 내용 확인 (마스킹 후)
daybrief init-profile --roots <연구 폴더>               # profile.proposed.yaml, journals.proposed.yaml 생성
# → 근거 확인 후 profile.yaml / journals.yaml로 옮기기
daybrief resolve-journals journals.yaml --mailto you@example.com
daybrief run --config profile.yaml --dry-run              # LLM 없이 수집만 확인
set ANTHROPIC_API_KEY=...                                 # Windows
set OPENALEX_API_KEY=...                                  # 무료, openalex.org/settings/api (2026-02부터 사실상 필수)
daybrief run --config profile.yaml
```
키는 파일이 아니라 사용자 환경변수에 둔다: `[Environment]::SetEnvironmentVariable("OPENALEX_API_KEY", "<키>", "User")`.
OpenAlex 키가 없으면 키 없는 공용 한도(IP당 하루 소액)를 넘거나 다음 페이지로 넘어갈 때 `401 Unauthorized`가 난다.

결과: `data/digest/YYYY-MM-DD.md`, `.json`, 그리고 바탕화면용 `dashboard/index.html`

## 바탕화면에 띄우기 (Windows)
1. 작업 스케줄러 등록 (엔진 레포 루트에서, 로그온 시 + 매일 07:00에 `daybrief run`):
   `powershell -ExecutionPolicy Bypass -File scripts/install_windows.ps1 -Config ../<private>/profile.yaml`
2. [Lively Wallpaper](https://github.com/rocksdanister/lively) 설치: `winget install rocksdanister.LivelyWallpaper` (또는 Microsoft Store). 한 번 실행해 둔다.
3. 라이브러리에 **원본 링크**로 등록 (엔진 레포 루트에서):
   `powershell -ExecutionPolicy Bypass -File scripts/install_lively.ps1 -Config ../<private>/profile.yaml`
   그 다음 Lively를 완전히 종료(트레이 → Exit)하고 다시 실행 → 라이브러리에서 **Daybrief** 선택.
   **주의:** Lively의 "+ 추가 → 파일 선택"으로 넣으면 HTML이 Lively 폴더에 *복사*되어 매일 갱신이 바탕화면에 반영되지 않는다. 반드시 스크립트로 등록할 것.
   파일 경로는 등록 시점에 고정되므로 레포를 옮기면 스크립트를 다시 실행한다.
4. 카드를 클릭하면 원문이 기본 브라우저에서 열린다 (Lively 설정에서 "배경화면 입력"이 켜져 있어야 함, 기본값 켜짐).
   페이지는 10분마다 스스로 새로고침하고, `daybrief run`이 끝날 때마다 파일이 갱신된다.
5. 바탕화면 조작: Lively는 **마우스 휠을 전달하지 않으므로** 열 오른쪽 ▲▼ 버튼·막대 클릭·손잡이 드래그로 스크롤한다.
   섹션당 `dashboard.max_per_section`개만 보이고, "외 n건 더 보기" / 상단 "전체 펼치기"로 숨긴 카드와 잘린 글을 그 자리에서 펼친다.
- **첫 클릭이 먹히지 않는 경우:** Lively는 맨 앞 창이 바탕화면일 때만 클릭을 넘긴다. 링크로 브라우저가 열린 뒤
  바탕화면을 누르면 첫 클릭은 바탕화면 활성화에만 쓰인다. `Win+D`로 바탕화면으로 돌아오면 바로 한 번에 눌린다.
- 바탕화면에서 `file://` 링크는 열리지 않는다 (Lively가 `https://<hash>.localhost/`로 페이지를 연다).
  모든 항목을 브라우저에서 보려면 탐색기에서 `dashboard/full.html`을 직접 연다.
- Lively 없이 보려면 `dashboard/full.html`(또는 `index.html`)을 브라우저로 열면 된다. 스타일만 바꿨을 때는 `daybrief render --config profile.yaml`로 수집 없이 재생성.

## 프로젝트 진행 요약 (Claude Code 로그, 로컬 전용)
`profile.yaml`의 `progress.projects`에 **요약할 폴더만** 적는다 (적지 않은 폴더의 대화는 읽지 않음).
`daybrief run`이 끝난 날마다 일간, 끝난 주·달마다 주간·월간 요약을 `data/progress/<프로젝트>/`에 만든다.
LLM에는 마스킹(실명·키·이메일·홈 경로)·절단된 요청/편집 파일/명령/커밋만 가고, 원본 로그는 기기 밖으로 나가지 않는다.
```bash
daybrief progress --config profile.yaml --preview   # LLM 없이: 요약 대상 날짜와 보낼 내용(data/logs/progress_preview.txt) 확인
```
Claude Code는 오래된 로그를 지우므로 `~/.claude/settings.json`에 `"cleanupPeriodDays": 365`를 권장.

### 오늘 진행 중 (바로 반영)
일간 요약은 하루가 끝난 뒤(다음 실행)에 만들어지므로, 그 사이 공백을 `daybrief serve`가 채운다.
- 5분마다 오늘의 Claude Code 로그·git을 보고 바탕화면 오른쪽 열 맨 위에 **진행 중** 카드를 올린다
  (세션 제목, 최근 요청, 편집 파일, 커밋 — LLM 없음).
- 활동이 바뀌었으면 최대 1시간에 한 번 저가 모델(`models.cheap`)로 짧은 요약을 붙인다 (첫 요약은 바로).
- 어제 카드는 다음 날 `daybrief run`이 일간 요약을 만들 때까지 남는다.
- 상태는 `dashboard/.live.json`(git 제외)에만 둔다. 설정: `progress.live: {minutes: 5, summary_minutes: 60, summarize: true}`,
  끄려면 `progress.live: false`. `daybrief serve`가 떠 있어야 한다 (`install_windows.ps1`은 `save:`가 있을 때 등록).

## 정부·지자체 지원사업 (보조금24)
1. [data.go.kr](https://www.data.go.kr/data/15113968/openapi.do) "행정안전부_대한민국 공공서비스(혜택) 정보" 활용신청 (자동승인).
2. 마이페이지의 일반 인증키(Decoding)를 **환경변수**로: `[Environment]::SetEnvironmentVariable("DATA_GO_KR_KEY", "<키>", "User")` (파일에 넣지 말 것).
3. `profile.yaml`의 `sources.gov24`에 지역(`agency_prefixes: [대구광역시]` 처럼 시·도 전체 이름), 분야, 제외 용어를 적고,
   `notices.situation`에 나이·거주 형태 등 자격 판단에 필요한 상황을 적는다. 카탈로그라서 첫 실행에만 전체가 판정되고 이후엔 새 서비스·새 회차만 올라온다.

## 채용·산학 공고 (잡알리오)
1. data.go.kr "재정경제부_공공기관 채용정보 조회서비스"(15125273) 활용신청. 같은 `DATA_GO_KR_KEY`를 쓰지만 API마다 신청이 따로 필요하다.
2. `sources.job_alio.include_terms`에 분야 단어를 적는다 (진행 중 공고 중 기관·제목·자격요건에 이 단어가 있는 것만 판정).
3. 판정은 **연구 → 공고 매칭**: 공고 요구 ↔ 내 연구 근거 쌍을 대야만 올라가고, 카드의 "매칭 근거"에 쌍이 표시된다.
   `career`는 시기·직무·지역 필터로만 쓰인다. 민간 기업 공고는 이 API에 없다.

## 기기 간 동기화 (git)
개인 인스턴스 폴더를 private git 레포로 두고 `profile.yaml`에 `sync: {git: true}`를 켜면,
`daybrief run`이 시작할 때 `git pull --rebase --autostash`, 끝나면 `data/digest`·`data/progress`만 커밋·push 한다.
- 같은 날 두 기기가 동시에 올린 digest는 자동으로 합친다. `profile.yaml` 같은 손으로 고치는 파일은 직접 커밋한다.
- 여러 기기에서 쓰면 `progress.per_device: true` → 일간 요약이 `날짜--컴퓨터이름.md`로 저장되고 주간·월간이 기기를 합친다.
- 작업 스케줄러에서 push하려면 그 계정에 GitHub 자격 증명이 있어야 한다 (`gh auth login` 후 git이 Git Credential Manager를 쓰면 됨).

## 바탕 이미지
`dashboard.background`(기본: `<profile.yaml 폴더>/background/`)에 이미지를 넣으면 가장 최근 파일이 대시보드 뒤에 깔리고,
Daybrief 패널은 반투명 블러로 글씨를 띄운다. 이미지는 `dashboard/bg.*`로 복사된다 (Lively는 대시보드 폴더만 읽을 수 있음).

## 논문 저장 (바탕화면 버튼)
`profile.yaml`에 `save: {dir: "D:/papers"}`를 넣으면 논문 카드마다 **저장** 버튼이 생긴다.
- 누르면 `dir/`에 `연도 1저자 - 제목.pdf`로 받는다. OA 위치(OpenAlex, arXiv·기관 저장소 우선)의 PDF만 받는다.
- OA PDF를 못 받으면(구독 논문, 출판사가 자동 다운로드를 막음) OA 페이지나 도서관 경유 링크가 브라우저로 열리고,
  폴더에는 그 링크(`.url`)가 남는다. 받은 PDF를 그 폴더에 넣으면 된다. 구독 논문은 자동으로 받지 않는다 (DESIGN §8.7).
- `dir/daybrief.bib`에 BibTeX(doi.org), `dir/saved.jsonl`에 저장 기록이 쌓인다. 저장한 버튼은 파랗게 표시된다.
- 버튼은 로컬 서버 `daybrief serve`(127.0.0.1만, 기기별 토큰)가 받는다. `install_windows.ps1`이 `save:`가 있으면
  로그온 시 창 없이 뜨는 작업(`daybrief-serve`)으로 등록한다. 서버가 꺼져 있으면 버튼이 흐려진다. 로그: `data/logs/serve.log`.

## 새 소스 추가
`src/daybrief/sources/<name>.py`에 `@register("<name>")` 클래스 하나 (`fetch(since, cfg) -> list[Item]`),
`sources/__init__.py`에 import 한 줄. 코어는 수정하지 않습니다.
