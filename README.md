# Notion Crawler — Structured Markdown Exporter

Notion 공개 페이지를 크롤링하여 Obsidian 호환 구조화 Markdown으로 출력하는 Python 스크립트입니다.

---

## 특징

- **TOC 스타일 자동 감지** — 섹션 헤딩(heading/sub_header) + 하위 페이지 패턴을 감지해 폴더/파일 계층으로 변환
- **계층 번호 자동 부여** — 섹션 폴더 `01. 제목/`, 노트 파일 `01.01. 제목.md` 형식으로 자동 번호 할당
- **번호 충돌 방지** — 제목에 이미 번호가 있으면 유지하고, 없는 항목만 다음 빈 번호를 배정
- **링크 전용 페이지 투명 처리** — 본문 없이 링크만 있는 중간 페이지는 건너뛰고 대상 페이지를 직접 사용
- **Obsidian 호환 frontmatter** — `type`, `creation date`, `tags`, `backlinks`, `outgoinglinks` 자동 생성
- **양방향 링크** — 부모 → 자식(outgoinglinks), 자식 → 부모(backlinks) 자동 삽입
- **에셋 로컬 저장** — 이미지·파일을 `00. attachments/` 폴더에 다운로드 후 URL 인코딩 상대 경로 참조
- **15+ 블록 타입 지원** — 텍스트, 헤더, 리스트, 체크박스, 코드, 표, 콜아웃, 토글, 이미지 등
- **인라인 서식** — 굵게, 기울임, 인라인 코드, 취소선, 하이퍼링크 보존
- **페이지네이션 지원** — 100개 초과 블록이 있는 페이지도 cursor 기반으로 전체 수집

---

## 요구사항

- Python 3.10 이상
- `requests` 라이브러리

```bash
pip install requests
# 또는
pip install -r requirements.txt
```

---

## 사용법

```bash
python "./03. Src/notion_crawler.py" <notion_url> [옵션]
```

### 옵션

| 옵션 | 기본값 | 설명 |
|------|--------|------|
| `--output`, `-o` | `.` (현재 디렉터리) | 출력 디렉터리 경로 |
| `--tags`, `-t` | (없음) | frontmatter에 추가할 태그 (쉼표 구분) |
| `--no-download` | (다운로드 활성화) | 이미지·파일 다운로드 생략, URL만 참조 |
| `--dry-run` | (파일 작성) | 파일 미작성, 수집된 트리 구조만 출력 |
| `--save-raw` | (저장 안 함) | 첫 번째 API 응답 JSON을 지정 파일에 저장 (디버깅용) |

### 실행 예시

```bash
# 기본 실행
python "./03. Src/notion_crawler.py" https://www.notion.so/페이지경로 --output ./output

# 태그 지정
python "./03. Src/notion_crawler.py" https://gymcoding.notion.site/페이지경로 \
  --output ./output --tags 강의,claude-code

# 에셋 다운로드 없이 빠르게 실행
python "./03. Src/notion_crawler.py" https://www.notion.so/페이지경로 \
  --output ./output --no-download

# 트리 구조 미리 확인 (파일 미작성)
python "./03. Src/notion_crawler.py" https://www.notion.so/페이지경로 --dry-run

# API 응답 저장 (이미지/구조 디버깅)
python "./03. Src/notion_crawler.py" https://www.notion.so/페이지경로 \
  --dry-run --save-raw raw_response.json
```

---

## 출력 구조

### TOC 스타일 (섹션 헤딩 + 하위 페이지 패턴)

루트 페이지의 content에 `heading`/`sub_header` 뒤에 child `page` 블록이 오면 TOC 스타일로 처리됩니다.

```
output/
└── Claude Code 강의 with 커서AI/     ← 루트 페이지 (항상 폴더)
    ├── _MOC_.md                       ← 루트 목차 (type: MOC)
    ├── 01. 시작하기 전에/             ← sub_header → 섹션 폴더
    │   ├── _MOC_.md
    │   ├── 00. attachments/
    │   ├── 01.01. 강의교안 & 소스코드.md
    │   └── 01.02. 터미널 익숙해지기.md
    ├── 02. 개발환경 구성/             ← 다음 sub_header → 섹션 폴더
    │   ├── _MOC_.md
    │   ├── 02.01. 개발환경 구성.md
    │   └── 02.02. 클로드 코드 설치.md
    └── 03. …/
```

### 일반 계층 스타일 (page 트리 구조)

TOC 패턴이 없으면 Notion 페이지 계층을 그대로 폴더/파일로 변환합니다.

```
output/
└── 페이지 제목/
    ├── _MOC_.md
    ├── 01. Part 1/
    │   ├── _MOC_.md
    │   ├── 00. attachments/
    │   ├── 01.01. Chapter.md
    │   └── 01.02. Chapter.md
    └── 02. Part 2/
        ├── _MOC_.md
        └── 02.01. Chapter.md
```

### 번호 부여 규칙

| 대상 | 형식 | 예시 |
|------|------|------|
| 섹션 폴더 | `NN. 제목/` | `01. 시작하기 전에/` |
| 섹션 내 노트 | `NN.NN. 제목.md` | `01.01. 강의교안 & 소스코드.md` |
| 제목에 번호 있으면 | 기존 번호 유지 | `03. 배포하기/` → `03.` 유지 |
| 번호 없으면 | 다음 빈 번호 자동 배정 | 충돌 없이 순서대로 |

### Frontmatter 형식

**MOC 파일 (`_MOC_.md`)**
```yaml
---
type: MOC
creation date: 2026-03-15 10:00
tags:
  - 강의
backlinks:
  - "[[Claude Code 강의 with 커서AI/_MOC_.md|Claude Code 강의 with 커서AI]]"
outgoinglinks:
  - "[[Claude Code 강의 with 커서AI/01. 시작하기 전에/_MOC_|시작하기 전에]]"
  - "[[Claude Code 강의 with 커서AI/02. 개발환경 구성/_MOC_|개발환경 구성]]"
---
```

**Note 파일 (`.md`)**
```yaml
---
type: Note
creation date: 2026-03-15 10:00
tags:
  - 강의
backlinks:
  - "[[Claude Code 강의 with 커서AI/01. 시작하기 전에/_MOC_.md|시작하기 전에]]"
outgoinglinks:
---
```

---

## 지원 블록 타입

| 블록 타입 | 변환 결과 |
|-----------|-----------|
| `header` | `## 제목` |
| `sub_header` | `### 제목` |
| `sub_sub_header` | `#### 제목` |
| `text` | 단락 텍스트 |
| `bulleted_list` | `- 항목` (중첩 지원) |
| `numbered_list` | `1. 항목` (중첩 지원) |
| `to_do` | `- [ ]` / `- [x]` |
| `quote` | `> 인용` |
| `callout` | `> 아이콘 텍스트` |
| `code` | ` ```언어 ... ``` ` |
| `divider` | `---` |
| `table` | Markdown 표 |
| `image` | `![캡션](경로)` + 로컬 저장 |
| `file` / `pdf` | 로컬 저장 링크 |
| `bookmark` | `[제목](URL)` |
| `video` / `embed` | URL 링크 |
| `equation` | `$$수식$$` |
| `toggle` | 굵은 제목 + 들여쓰기 본문 |
| `column_list` | 열 순서대로 순차 출력 |

---

## 처리 파이프라인

```
URL 입력
  │
  ▼
[1] pageId 추출
    URL 경로의 32자리 hex 또는 HTML에서 "pageId" 파싱
  │
  ▼
[2] 블록 수집 (BFS + 페이지네이션)
    POST /api/v3/loadCachedPageChunk
    cursor 기반으로 100개 초과 블록도 전체 수집
    page 타입 블록 발견 시 해당 pageId를 큐에 추가
  │
  ▼
[3] 페이지 트리 구성
    ① TOC 스타일 감지: heading 뒤에 page 블록 패턴
       → heading → 섹션 폴더, page → NN.NN. 노트 파일
       → 링크 전용 페이지는 대상으로 대체
    ② 일반 스타일: page 계층 그대로 트리 구성
  │
  ▼
[4] 경로 할당
    루트:         <출력경로>/<제목>/
    섹션 폴더:    <루트>/<NN>. <제목>/          (pre_numbered)
    섹션 내 노트: <섹션폴더>/<NN>.<NN>. <제목>.md  (pre_numbered)
    일반 폴더:    <부모>/<N>. <제목>/
    일반 파일:    <부모>/<N>. <제목>.md
  │
  ▼
[5] 파일 출력 (1차)
    폴더 → _MOC_.md 생성 (outgoinglinks 포함)
    리프 → .md 생성
    이미지/파일 → 00. attachments/ 로컬 저장 (경로 URL 인코딩)
  │
  ▼
[6] backlinks 삽입 (2차)
    부모 노드 정보를 자식 파일의 backlinks에 주입
```

---

## 주의사항

- **공개 페이지 전용** — 비공개 Notion 페이지는 인증 토큰 없이 접근 불가합니다.
- **비공식 API 사용** — Notion의 `/api/v3/loadCachedPageChunk`는 공식 지원 API가 아니므로 Notion 정책 변경 시 동작이 바뀔 수 있습니다.
- **이미지 다운로드** — Notion 내부 이미지는 공개 프록시(`notion.so/image/...`)를 통해 다운로드합니다. 페이지 공개 설정에 따라 다운로드가 제한될 수 있습니다.
- **rate limit** — 페이지가 많을 경우 요청 실패 시 자동으로 지수 백오프(최대 3회) 재시도합니다.

---

## 파일 구성

```
03. Src/
├── notion_crawler.py   # 메인 스크립트 (단일 파일)
├── requirements.txt    # 의존성 목록
└── README.md           # 이 문서
```
