#!/usr/bin/env python3
"""
Notion Page Crawler → Structured Markdown Exporter
====================================================
설계 기반: 02. Review/notion_to_md_analysis_and_design.md
출력 형식:  01. Format/강의/

사용법:
  python notion_crawler.py <notion_url> [--output <dir>] [--tags <tag1,tag2>] [--no-download]

요구사항:
  pip install requests
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Optional

try:
    import requests
except ImportError:
    print("Error: 'requests' 패키지가 필요합니다. 실행: pip install requests")
    sys.exit(1)


# ─── 상수 ────────────────────────────────────────────────────────────────────

CHUNK_URL = "https://www.notion.so/api/v3/loadCachedPageChunk"
HTTP_HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
}


# ─── Notion API ───────────────────────────────────────────────────────────────

def extract_page_id(url: str) -> str:
    """Notion URL에서 pageId(UUID 형식)를 추출한다."""
    # URL 경로 끝 32자리 hex → UUID
    m = re.search(r"([0-9a-f]{32})(?:[?#&]|$)", url.lower())
    if m:
        raw = m.group(1)
        return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"

    # 이미 UUID 형식
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", url.lower())
    if m:
        return m.group(1)

    # HTML에서 pageId 추출
    print(f"  URL에서 pageId를 직접 추출하지 못해 HTML을 로드합니다: {url}", file=sys.stderr)
    resp = requests.get(url, headers=HTTP_HEADERS, timeout=20)
    resp.raise_for_status()
    m = re.search(r'"pageId"\s*:\s*"([0-9a-f-]{36})"', resp.text)
    if m:
        return m.group(1)

    raise ValueError(f"pageId를 찾을 수 없습니다: {url}")


def fetch_chunk(page_id: str, cursor: Optional[dict] = None, retries: int = 3) -> dict:
    """Notion 비공개 API로 페이지 청크를 가져온다."""
    payload = {
        "page": {"id": page_id},
        "chunkNumber": 0,
        "limit": 100,
        "cursor": cursor or {"stack": []},
        "verticalColumns": False,
    }
    for attempt in range(retries):
        try:
            resp = requests.post(
                CHUNK_URL, json=payload, headers=HTTP_HEADERS, timeout=30
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            if attempt == retries - 1:
                raise
            wait = 2 ** attempt
            print(f"  재시도 {attempt + 1}/{retries} ({wait}s 대기): {exc}", file=sys.stderr)
            time.sleep(wait)


def fetch_all_chunks(page_id: str) -> tuple:
    """cursor 페이지네이션을 처리하며 페이지의 모든 블록을 수집한다."""
    all_blocks: dict = {}
    first_data: Optional[dict] = None
    cursor = None
    page_num = 0

    while True:
        data = fetch_chunk(page_id, cursor=cursor)
        if first_data is None:
            first_data = data

        record_map = data.get("recordMap") or data.get("record_map") or {}
        blocks = record_map.get("block") or {}
        for bid, entry in blocks.items():
            if entry and entry.get("value"):
                b = entry["value"]
                block_id = b.get("id", bid)
                all_blocks[block_id] = b

        page_num += 1
        # cursor stack이 비어 있으면 마지막 청크
        cursor_data = data.get("cursor") or {}
        stack = cursor_data.get("stack") or []
        if not stack:
            break
        cursor = cursor_data
        print(f"    청크 {page_num} 완료, 다음 청크 요청 중...", file=sys.stderr)

    return all_blocks, first_data


def collect_all_blocks(root_id: str, save_raw: Optional[Path] = None) -> dict:
    """루트 페이지부터 BFS로 모든 블록을 수집한다.

    save_raw: 지정 시 첫 번째 API 응답 JSON을 해당 경로에 저장 (디버깅용)
    """
    all_blocks: dict = {}
    queue: deque = deque([root_id])
    visited_pages: set = set()
    first_page = True

    while queue:
        page_id = queue.popleft()
        if page_id in visited_pages:
            continue
        visited_pages.add(page_id)

        print(f"  페이지 수집: {page_id}", file=sys.stderr)
        try:
            page_blocks, first_data = fetch_all_chunks(page_id)
        except Exception as exc:
            print(f"  경고: {page_id} 수집 실패 – {exc}", file=sys.stderr)
            continue

        # 첫 응답을 파일로 저장 (--save-raw)
        if first_page and save_raw and first_data:
            save_raw.write_text(
                json.dumps(first_data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"  원시 응답 저장: {save_raw}", file=sys.stderr)
        first_page = False

        if not page_blocks:
            print(f"  경고: block 데이터 없음 – {page_id}", file=sys.stderr)

        all_blocks.update(page_blocks)

        # 자식 page 블록을 큐에 추가
        # content 배열의 ID가 all_blocks에 없을 수 있으므로 UUID 정규화 후 재시도
        if page_id in all_blocks:
            for child_id in (all_blocks[page_id].get("content") or []):
                child = all_blocks.get(child_id)
                if child is None:
                    # 대시 없는 형식으로 저장됐을 수 있으므로 정규화 재시도
                    norm = _normalize_id(child_id)
                    child = all_blocks.get(norm)
                if child and child.get("type") == "page":
                    queue.append(child.get("id", child_id))
        else:
            print(f"  경고: 루트 블록({page_id})이 응답에 없음", file=sys.stderr)

    type_dist: dict = {}
    for b in all_blocks.values():
        t = b.get("type", "unknown")
        type_dist[t] = type_dist.get(t, 0) + 1
    summary = ", ".join(f"{t}:{n}" for t, n in sorted(type_dist.items()))
    print(f"  수집 완료 – 전체 블록: {len(all_blocks)} [{summary}]", file=sys.stderr)
    return all_blocks


def _normalize_id(block_id: str) -> str:
    """32자리 hex → UUID(with dashes) 형식으로 정규화."""
    raw = block_id.replace("-", "")
    if len(raw) == 32 and all(c in "0123456789abcdef" for c in raw.lower()):
        return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
    return block_id


# ─── 텍스트 헬퍼 ──────────────────────────────────────────────────────────────

def get_plain_text(prop) -> str:
    """Notion rich-text 속성에서 순수 문자열 추출."""
    if prop is None:
        return ""
    if isinstance(prop, str):
        return prop
    result = []
    for seg in prop:
        if isinstance(seg, list) and seg:
            result.append(str(seg[0]))
        elif isinstance(seg, str):
            result.append(seg)
    return "".join(result)


def get_rich_text_md(prop) -> str:
    """Notion rich-text 속성을 Markdown 인라인 포맷으로 변환."""
    if prop is None:
        return ""
    parts = []
    for seg in prop:
        if isinstance(seg, str):
            parts.append(seg)
            continue
        if not isinstance(seg, list) or not seg:
            continue
        text = str(seg[0])
        annotations = seg[1] if len(seg) > 1 else []
        bold = italic = code = strike = False
        link: Optional[str] = None
        for ann in annotations:
            if not isinstance(ann, list) or not ann:
                continue
            t = ann[0]
            v = ann[1] if len(ann) > 1 else None
            if t == "b":
                bold = True
            elif t == "i":
                italic = True
            elif t == "c":
                code = True
            elif t == "s":
                strike = True
            elif t == "a":
                link = v
        # 코드는 단독 적용
        if code:
            text = f"`{text}`"
        else:
            if strike:
                text = f"~~{text}~~"
            if bold:
                text = f"**{text}**"
            if italic:
                text = f"*{text}*"
        if link:
            text = f"[{text}]({link})"
        parts.append(text)
    return "".join(parts)


def get_block_title_md(block: dict) -> str:
    """블록의 title 속성을 Markdown으로 반환."""
    props = block.get("properties") or {}
    return get_rich_text_md(props.get("title"))


def get_block_title_plain(block: dict) -> str:
    """블록의 title 속성을 순수 텍스트로 반환."""
    props = block.get("properties") or {}
    return get_plain_text(props.get("title"))


# ─── TOC 헬퍼 ────────────────────────────────────────────────────────────────

def _extract_number(title: str) -> Optional[int]:
    """'01. 제목' 형태에서 선행 번호를 추출한다. 없으면 None."""
    m = re.match(r'^(\d{1,2})\.\s', title)
    return int(m.group(1)) if m else None


def _strip_number(title: str) -> str:
    """'01. 제목' 또는 '01.02. 제목'에서 선행 번호+점+공백을 제거한다."""
    return re.sub(r'^\d{1,2}\.\d{0,2}\.?\s+', '', title).strip()


def _is_toc_style(content_ids: list, all_blocks: dict) -> bool:
    """heading 블록 뒤에 page 블록이 오면 TOC 스타일로 판정한다."""
    found_heading = False
    for cid in content_ids:
        b = all_blocks.get(cid)
        if not b:
            continue
        t = b.get("type", "")
        if t in ("header", "sub_header"):
            found_heading = True
        elif t == "page" and found_heading:
            return True
    return False


def _is_link_only(page_id: str, all_blocks: dict) -> Optional[str]:
    """페이지 본문이 page/file/divider 블록만으로 구성된 경우(링크 전용)
    첫 번째 page 자식 ID를 반환한다. 실제 콘텐츠가 있으면 None."""
    block = all_blocks.get(page_id)
    if not block:
        return None
    content = block.get("content") or []
    if not content:
        return None
    for cid in content:
        cb = all_blocks.get(cid)
        if not cb:
            continue
        if cb.get("type") not in ("page", "file", "pdf", "divider"):
            return None  # 실제 콘텐츠 블록 존재 → 링크 전용 아님
    # 모든 콘텐츠가 page/file/divider → 첫 page 자식 반환
    for cid in content:
        cb = all_blocks.get(cid)
        if cb and cb.get("type") == "page":
            return cid
    return None


# ─── 페이지 트리 ──────────────────────────────────────────────────────────────

class PageNode:
    """Notion 페이지 하나를 나타내는 트리 노드."""

    def __init__(self, block_id: str, title: str, parent_id: Optional[str]):
        self.block_id = block_id
        self.title = title
        self.parent_id = parent_id
        self.children: list["PageNode"] = []   # 자식 page 노드
        self.is_folder: bool = False           # True → 폴더 + _MOC_.md
        self.abs_path: Path = Path()           # 출력 절대 경로
        self.pre_numbered: bool = False        # True → 제목에 번호 포함, assign_paths 접두사 스킵

    def __repr__(self):
        return f"PageNode({self.title!r}, folder={self.is_folder})"


def build_page_tree(root_id: str, all_blocks: dict) -> Optional[PageNode]:
    """수집된 블록에서 페이지 트리를 구성한다.

    루트 페이지 content에 heading(sub_header/header) + page 패턴이 있으면
    TOC 스타일로 처리하고, 그렇지 않으면 기존 계층 방식을 사용한다.
    """
    root_block = all_blocks.get(root_id)
    if not root_block:
        return None

    title = get_block_title_plain(root_block) or "Untitled"
    root_node = PageNode(root_id, title, None)
    root_node.is_folder = True

    content_ids = root_block.get("content") or []

    if _is_toc_style(content_ids, all_blocks):
        _build_toc_children(root_node, content_ids, all_blocks)
    else:
        _build_regular_children(root_node, content_ids, all_blocks)

    return root_node


def _build_regular_children(node: PageNode, content_ids: list, all_blocks: dict):
    """기존 방식: page 타입 자식을 재귀 수집한다."""
    for child_id in content_ids:
        child_block = all_blocks.get(child_id)
        if not child_block or child_block.get("type") != "page":
            continue
        child_title = get_block_title_plain(child_block) or "Untitled"
        child_node = PageNode(child_id, child_title, node.block_id)
        _build_regular_children(child_node, child_block.get("content") or [], all_blocks)
        child_node.is_folder = len(child_node.children) > 0
        node.children.append(child_node)


def _build_toc_children(parent_node: PageNode, content_ids: list, all_blocks: dict):
    """TOC 스타일 트리 구성.

    heading(header/sub_header) → 섹션 폴더 (01. 제목/)
    이하 page 블록 → 계층 번호 노트 (01.01. 제목.md)
    heading 이전에 나타나는 page → 루트 직속 노드
    링크 전용 페이지는 투명하게 건너뛰고 대상 페이지를 직접 사용한다.
    """
    # ── 1. heading 기준으로 섹션 파싱 ────────────────────────────────────────
    # 각 섹션: (heading_title | None, [page_block_ids])
    sections: list = []
    current_heading: Optional[str] = None
    current_pages: list = []

    for cid in content_ids:
        b = all_blocks.get(cid)
        if not b:
            continue
        btype = b.get("type", "")
        if btype in ("header", "sub_header"):
            if current_heading is not None or current_pages:
                sections.append((current_heading, current_pages))
            current_heading = get_block_title_plain(b) or "Section"
            current_pages = []
        elif btype == "page":
            current_pages.append(cid)
        # text/divider 등 기타 블록은 구조 분류에서 제외

    if current_heading is not None or current_pages:
        sections.append((current_heading, current_pages))

    # ── 2. 기존 번호 수집 (충돌 방지) ────────────────────────────────────────
    used_nums: set = set()
    for heading_title, _ in sections:
        if heading_title:
            n = _extract_number(heading_title)
            if n is not None:
                used_nums.add(n)

    # ── 3. 섹션 → 노드 생성 ──────────────────────────────────────────────────
    auto_counter = 1

    for heading_title, page_ids in sections:
        if heading_title is None:
            # heading 이전 고아 page → 루트 직속 (번호 없이)
            for page_id in page_ids:
                pb = all_blocks.get(page_id)
                if not pb:
                    continue
                pt = get_block_title_plain(pb) or "Untitled"
                child = PageNode(page_id, pt, parent_node.block_id)
                child.is_folder = False
                parent_node.children.append(child)
            continue

        # 섹션 번호 결정
        sec_num = _extract_number(heading_title)
        if sec_num is None:
            while auto_counter in used_nums:
                auto_counter += 1
            sec_num = auto_counter
            used_nums.add(sec_num)
        auto_counter = sec_num + 1

        clean_heading = _strip_number(heading_title)
        section_node = PageNode(
            block_id=f"__toc_{sec_num:02d}__",
            title=f"{sec_num:02d}. {clean_heading}",
            parent_id=parent_node.block_id,
        )
        section_node.is_folder = True
        section_node.pre_numbered = True
        parent_node.children.append(section_node)

        # ── 섹션 내 노트 배정 ────────────────────────────────────────────────
        item_idx = 1
        for page_id in page_ids:
            pb = all_blocks.get(page_id)
            if not pb:
                continue

            # 링크 전용 페이지 → 대상 페이지를 직접 사용
            target_id = _is_link_only(page_id, all_blocks)
            if target_id:
                actual_id = target_id
                tb = all_blocks.get(target_id)
                raw_title = get_block_title_plain(tb) if tb else "Untitled"
            else:
                actual_id = page_id
                raw_title = get_block_title_plain(pb) or "Untitled"

            note_title = f"{sec_num:02d}.{item_idx:02d}. {_strip_number(raw_title)}"
            note_node = PageNode(
                block_id=actual_id,
                title=note_title,
                parent_id=section_node.block_id,
            )
            note_node.is_folder = False
            note_node.pre_numbered = True
            section_node.children.append(note_node)
            item_idx += 1


# ─── 파일명/경로 ──────────────────────────────────────────────────────────────

def sanitize_filename(name: str) -> str:
    """파일명으로 사용할 수 없는 문자를 치환·정리한다."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name[:120] if len(name) > 120 else name


def assign_paths(node: PageNode, parent_path: Path, index: int):
    """트리 전체에 출력 절대 경로를 재귀적으로 할당한다.

    index=0  → 루트 노드 (항상 폴더)
    index>=1 → 자식 노드 (01., 02., ... 접두사)
    """
    safe = sanitize_filename(node.title)

    if index == 0:
        # 루트: 폴더명 = 제목 그대로 (접두사 없음)
        node.abs_path = parent_path / safe
        node.is_folder = True
    elif node.pre_numbered:
        # TOC 스타일: 제목에 이미 번호 포함 → 접두사 없이 그대로 사용
        if node.is_folder:
            node.abs_path = parent_path / safe
        else:
            node.abs_path = parent_path / f"{safe}.md"
    else:
        prefix = f"{index:02d}. "
        if node.is_folder:
            node.abs_path = parent_path / f"{prefix}{safe}"
        else:
            node.abs_path = parent_path / f"{prefix}{safe}.md"

    child_parent = node.abs_path if node.is_folder else parent_path
    for i, child in enumerate(node.children, start=1):
        assign_paths(child, child_parent, i)


def node_link_target(node: PageNode, output_root: Path) -> str:
    """Obsidian 링크용 상대 경로 문자열 (확장자 없음, _MOC_ 포함)."""
    if node.is_folder:
        rel = node.abs_path.relative_to(output_root)
        return str(rel / "_MOC_").replace("\\", "/")
    else:
        rel = node.abs_path.with_suffix("").relative_to(output_root)
        return str(rel).replace("\\", "/")


def moc_link_target(node: PageNode, output_root: Path) -> str:
    """backlink용 _MOC_.md 경로 (확장자 포함)."""
    if node.is_folder:
        rel = node.abs_path.relative_to(output_root)
        return str(rel / "_MOC_.md").replace("\\", "/")
    else:
        rel = node.abs_path.relative_to(output_root)
        return str(rel).replace("\\", "/")


# ─── 에셋 다운로드 ────────────────────────────────────────────────────────────

class AssetDownloader:
    """이미지/파일 에셋을 로컬에 저장하고 상대 경로를 반환한다."""

    def __init__(self, attachment_dir: Path, enabled: bool = True):
        self.attachment_dir = attachment_dir
        self.enabled = enabled
        self._cache: dict = {}  # url → relative_path string

    def handle(self, url: str, asset_type: str = "image") -> str:
        if not url:
            return url
        # attachment: / data: 등 비HTTP URI는 다운로드 불가 → 스킵
        if not url.startswith(("http://", "https://")):
            print(f"    건너뜀 (비HTTP URI): {url[:80]}", file=sys.stderr)
            return ""
        if url in self._cache:
            return self._cache[url]
        if not self.enabled:
            self._cache[url] = url
            return url

        try:
            # S3 서명 URL 등 쿼리스트링 제거 후 path에서만 파일명 추출
            parsed = urllib.parse.urlparse(url)
            raw_name = urllib.parse.unquote(Path(parsed.path).name)
            # 쿼리스트링이 path에 붙어 있는 경우 분리
            raw_name = raw_name.split("?")[0]
            filename = raw_name if raw_name and "." in raw_name else ""
            if not filename:
                ext = {"image": ".png", "pdf": ".pdf"}.get(asset_type, ".bin")
                filename = f"asset_{len(self._cache):04d}{ext}"
            # 파일명 정규화 (100자 제한)
            filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', filename)
            filename = re.sub(r'_+', '_', filename)
            filename = filename[:100]

            self.attachment_dir.mkdir(parents=True, exist_ok=True)
            dest = self.attachment_dir / filename
            # 중복 처리
            stem, suffix = dest.stem, dest.suffix
            counter = 1
            while dest.exists():
                dest = dest.parent / f"{stem}_{counter}{suffix}"
                counter += 1

            download_headers = {
                **HTTP_HEADERS,
                "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
                "Referer": "https://www.notion.so/",
            }
            resp = requests.get(url, headers=download_headers, timeout=30, stream=True)
            if not resp.ok:
                print(f"    경고: HTTP {resp.status_code} – {url[:100]}", file=sys.stderr)
            resp.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(8192):
                    f.write(chunk)

            rel = urllib.parse.quote(f"00. attachments/{dest.name}", safe="/")
            self._cache[url] = rel
            print(f"    에셋 저장: {dest.name}", file=sys.stderr)
            return rel
        except Exception as exc:
            print(f"    경고: 에셋 다운로드 실패 {url[:120]}... – {exc}", file=sys.stderr)
            self._cache[url] = url
            return url


def _pick_http_url(*candidates) -> str:
    """후보 URL 중 http(s):// 로 시작하는 첫 번째 값을 반환한다.
    attachment: / data: 등 Notion 내부 URI는 건너뜀."""
    for url in candidates:
        if url and isinstance(url, str) and url.startswith(("http://", "https://")):
            return url
    return ""


_NOTION_S3_HOSTS = (
    "prod-files-secure.s3",
    "secure.notion-static.com",
    "notion-static.com",
    "s3.us-west-2.amazonaws.com",
    "s3-us-west-2.amazonaws.com",
)


def _is_notion_internal_image(url: str) -> bool:
    """Notion 내부 S3에 저장된 이미지 URL 여부."""
    return any(h in url for h in _NOTION_S3_HOSTS)


def _notion_image_proxy(source_url: str, block_id: str, space_id: str = "") -> str:
    """공개 페이지에서 인증 없이 접근 가능한 Notion 이미지 프록시 URL 생성.
    형식: https://www.notion.so/image/{encoded_url}?table=block&id={block_id}&spaceId={spaceId}&cache=v2
    spaceId 를 포함해야 프록시가 정상 응답함.
    """
    encoded = urllib.parse.quote(source_url, safe="")
    params = f"table=block&id={block_id}&spaceId={space_id}&userId=&cache=v2"
    return f"https://www.notion.so/image/{encoded}?{params}"


# ─── 블록 렌더러 ──────────────────────────────────────────────────────────────

class BlockRenderer:
    """Notion 블록을 Markdown 줄 목록으로 변환한다."""

    def __init__(self, all_blocks: dict, downloader: AssetDownloader):
        self.all_blocks = all_blocks
        self.dl = downloader

    def render_page_body(self, page_id: str) -> list:
        """page 블록의 본문 자식 블록들을 렌더링한다 (page 타입 자식 제외)."""
        page_block = self.all_blocks.get(page_id)
        if not page_block:
            return []
        lines = []
        visited: set = set()
        for child_id in (page_block.get("content") or []):
            child = self.all_blocks.get(child_id)
            if child and child.get("type") != "page":
                lines.extend(self._render(child_id, depth=0, visited=visited))
        return lines

    # ── 개별 블록 렌더 ──────────────────────────────────────────────────────

    def _render(self, block_id: str, depth: int, visited: set) -> list:
        if block_id in visited:
            return []
        visited.add(block_id)

        b = self.all_blocks.get(block_id)
        if not b:
            return []

        btype = b.get("type", "")
        props = b.get("properties") or {}
        indent = "  " * depth
        lines = []

        if btype == "page":
            return []  # 트리 레벨에서 처리

        elif btype == "header":
            text = get_rich_text_md(props.get("title"))
            if text:
                lines += [f"## {text}", ""]

        elif btype == "sub_header":
            text = get_rich_text_md(props.get("title"))
            if text:
                lines += [f"### {text}", ""]

        elif btype == "sub_sub_header":
            text = get_rich_text_md(props.get("title"))
            if text:
                lines += [f"#### {text}", ""]

        elif btype == "text":
            text = get_rich_text_md(props.get("title"))
            if text:
                lines += [f"{indent}{text}", ""]
            else:
                lines.append("")

        elif btype == "bulleted_list":
            text = get_rich_text_md(props.get("title"))
            lines.append(f"{indent}- {text}")
            for cid in (b.get("content") or []):
                child = self.all_blocks.get(cid)
                if child and child.get("type") != "page":
                    lines.extend(self._render(cid, depth + 1, visited))
            return lines  # children already handled

        elif btype == "numbered_list":
            text = get_rich_text_md(props.get("title"))
            lines.append(f"{indent}1. {text}")
            for cid in (b.get("content") or []):
                child = self.all_blocks.get(cid)
                if child and child.get("type") != "page":
                    lines.extend(self._render(cid, depth + 1, visited))
            return lines

        elif btype == "to_do":
            text = get_rich_text_md(props.get("title"))
            checked_prop = props.get("checked")
            checked = (
                checked_prop
                and isinstance(checked_prop, list)
                and checked_prop[0]
                and (
                    checked_prop[0] == "Yes"
                    or (isinstance(checked_prop[0], list) and checked_prop[0] and checked_prop[0][0] == "Yes")
                )
            )
            mark = "x" if checked else " "
            lines.append(f"{indent}- [{mark}] {text}")

        elif btype == "quote":
            text = get_rich_text_md(props.get("title"))
            lines += [f"> {text}", ""]

        elif btype == "callout":
            text = get_rich_text_md(props.get("title"))
            fmt = b.get("format") or {}
            icon = fmt.get("page_icon", "")
            prefix = f"{icon} " if icon else ""
            lines += [f"> {prefix}{text}", ""]
            for cid in (b.get("content") or []):
                child = self.all_blocks.get(cid)
                if child and child.get("type") != "page":
                    sub = self._render(cid, depth, visited)
                    lines.extend((f"> {l}" if l else ">") for l in sub)
            return lines

        elif btype == "code":
            text = get_plain_text(props.get("title"))
            lang_raw = props.get("language")
            lang = ""
            if lang_raw:
                lang = get_plain_text(lang_raw).lower()
                lang = "" if lang == "plain text" else lang
            lines += [f"```{lang}", text, "```", ""]

        elif btype == "divider":
            lines += ["---", ""]

        elif btype == "image":
            fmt = b.get("format") or {}
            source = get_plain_text(props.get("source"))
            display_source = fmt.get("display_source", "")
            space_id = b.get("space_id", "")
            print(
                f"    [이미지] id={block_id[:8]} "
                f"source={source[:60]!r} "
                f"display_source={str(display_source)[:60]!r}",
                file=sys.stderr,
            )
            url = _pick_http_url(display_source, source)
            if url:
                # Notion 내부 S3 이미지 → 공개 프록시 URL로 변환
                # proxy에는 서명 없는 순수 S3 URL(쿼리스트링 제외)이 필요
                if _is_notion_internal_image(url):
                    if source and source.startswith("http"):
                        proxy_src = source.split("?")[0]
                    else:
                        proxy_src = url.split("?")[0]
                    url = _notion_image_proxy(proxy_src, block_id, space_id)
            elif source.startswith("attachment:"):
                # attachment: URI → proxy에 인코딩하여 시도
                url = _notion_image_proxy(source, block_id, space_id)
                print(f"    [이미지] attachment URI → proxy 시도", file=sys.stderr)
            if url:
                rel = self.dl.handle(url, "image")
                caption = get_rich_text_md(props.get("caption")) or ""
                lines += [f"![{caption}]({rel})", ""]

        elif btype in ("file", "pdf"):
            fmt = b.get("format") or {}
            url = _pick_http_url(fmt.get("display_source"), get_plain_text(props.get("source")))
            label = get_plain_text(props.get("title")) or url
            if url:
                rel = self.dl.handle(url, btype)
                lines += [f"[{label}]({rel})", ""]

        elif btype == "video":
            url = get_plain_text(props.get("source"))
            if url:
                lines += [f"[동영상]({url})", ""]

        elif btype == "bookmark":
            url = (
                get_plain_text(props.get("link"))
                or get_plain_text(props.get("source"))
            )
            title_text = get_rich_text_md(props.get("title")) or url
            if url:
                lines += [f"[{title_text}]({url})", ""]

        elif btype == "embed":
            url = get_plain_text(props.get("source"))
            if url:
                lines += [f"[Embed]({url})", ""]

        elif btype == "equation":
            expr = get_plain_text(props.get("title"))
            lines += [f"$$", expr, "$$", ""]

        elif btype == "toggle":
            text = get_rich_text_md(props.get("title"))
            lines.append(f"{indent}**{text}**")
            for cid in (b.get("content") or []):
                child = self.all_blocks.get(cid)
                if child and child.get("type") != "page":
                    lines.extend(self._render(cid, depth + 1, visited))
            return lines

        elif btype == "table":
            lines.extend(self._render_table(b, visited))
            return lines

        elif btype == "table_row":
            return []  # table에서 처리

        elif btype == "column_list":
            for cid in (b.get("content") or []):
                col = self.all_blocks.get(cid)
                if col and col.get("type") == "column":
                    for ccid in (col.get("content") or []):
                        cc = self.all_blocks.get(ccid)
                        if cc and cc.get("type") != "page":
                            lines.extend(self._render(ccid, depth, visited))
            return lines

        elif btype in ("column", "breadcrumb", "table_of_contents"):
            return []

        else:
            # 알 수 없는 블록: title 있으면 텍스트로 출력
            text = get_rich_text_md(props.get("title"))
            if text:
                lines += [f"{indent}{text}", ""]

        # 자식 블록 렌더 (이미 처리한 타입 제외)
        already_handled = {
            "bulleted_list", "numbered_list", "callout",
            "toggle", "column_list", "column", "table",
        }
        if btype not in already_handled:
            for cid in (b.get("content") or []):
                child = self.all_blocks.get(cid)
                if child and child.get("type") not in ("page", "table_row"):
                    lines.extend(self._render(cid, depth, visited))

        return lines

    def _render_table(self, table_block: dict, visited: set) -> list:
        rows = []
        for rid in (table_block.get("content") or []):
            rb = self.all_blocks.get(rid)
            if rb and rb.get("type") == "table_row":
                rows.append(rb)
                visited.add(rid)
        if not rows:
            return []

        fmt = table_block.get("format") or {}
        col_order = fmt.get("table_block_column_order") or []
        has_header = bool(fmt.get("table_block_column_header", False))

        if not col_order:
            col_order = list((rows[0].get("properties") or {}).keys())
        if not col_order:
            return []

        def cell_text(row, key):
            val = (row.get("properties") or {}).get(key)
            raw = get_plain_text(val) if val else ""
            return raw.replace("|", "\\|").replace("\n", "<br>")

        all_rows = [[cell_text(r, k) for k in col_order] for r in rows]

        if has_header and all_rows:
            header, data = all_rows[0], all_rows[1:]
        else:
            header = [f"Col{i + 1}" for i in range(len(col_order))]
            data = all_rows

        sep = ["---"] * len(col_order)
        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(sep) + " |",
        ]
        for row in data:
            lines.append("| " + " | ".join(row) + " |")
        lines.append("")
        return lines


# ─── Frontmatter ──────────────────────────────────────────────────────────────

def make_frontmatter(
    node_type: str,
    creation_date: str,
    tags: list,
    backlinks: list,
    outgoinglinks: list,
) -> str:
    def _list_block(items: list) -> str:
        if not items:
            return ""
        return "\n" + "\n".join(f'  - "{item}"' for item in items)

    tags_block = (
        "\n" + "\n".join(f"  - {t}" for t in tags) if tags else ""
    )

    return (
        f"---\n"
        f"type: {node_type}\n"
        f"creation date: {creation_date}\n"
        f"tags:{tags_block}\n"
        f"backlinks:{_list_block(backlinks)}\n"
        f"outgoinglinks:{_list_block(outgoinglinks)}\n"
        f"---\n"
        f"---\n\n"
    )


# ─── 파일 출력 ────────────────────────────────────────────────────────────────

def write_tree(
    root_node: PageNode,
    all_blocks: dict,
    output_root: Path,
    tags: list,
    download_assets: bool,
):
    """트리 전체를 재귀적으로 파일 시스템에 출력한다."""
    creation_date = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 1차: 파일 작성 (backlinks는 빈 상태)
    _write_node(root_node, all_blocks, output_root, tags, creation_date, download_assets)

    # 2차: backlinks 삽입
    node_map: dict = {}
    _collect_node_map(root_node, node_map)
    _fill_backlinks(root_node, node_map, output_root)


def _write_node(
    node: PageNode,
    all_blocks: dict,
    output_root: Path,
    tags: list,
    creation_date: str,
    download_assets: bool,
):
    if node.is_folder:
        folder = node.abs_path
        folder.mkdir(parents=True, exist_ok=True)
        attachment_dir = folder / "00. attachments"
        downloader = AssetDownloader(attachment_dir, download_assets)
        renderer = BlockRenderer(all_blocks, downloader)

        # outgoinglinks: 자식 페이지 링크
        outgoing = [
            f"[[{node_link_target(c, output_root)}|{c.title}]]"
            for c in node.children
        ]
        body = "\n".join(renderer.render_page_body(node.block_id))
        fm = make_frontmatter("MOC", creation_date, tags, [], outgoing)
        moc_file = folder / "_MOC_.md"
        moc_file.write_text(fm + body, encoding="utf-8")
        print(f"  작성: {moc_file.relative_to(output_root)}", file=sys.stderr)

        for child in node.children:
            _write_node(child, all_blocks, output_root, tags, creation_date, download_assets)

    else:
        # 리프 노드 → .md 파일
        parent_folder = node.abs_path.parent
        attachment_dir = parent_folder / "00. attachments"
        downloader = AssetDownloader(attachment_dir, download_assets)
        renderer = BlockRenderer(all_blocks, downloader)

        body = "\n".join(renderer.render_page_body(node.block_id))
        fm = make_frontmatter("Note", creation_date, tags, [], [])
        node.abs_path.write_text(fm + body, encoding="utf-8")
        print(f"  작성: {node.abs_path.relative_to(output_root)}", file=sys.stderr)


def _collect_node_map(node: PageNode, node_map: dict):
    node_map[node.block_id] = node
    for child in node.children:
        _collect_node_map(child, node_map)


def _fill_backlinks(node: PageNode, node_map: dict, output_root: Path):
    """각 파일에 backlinks를 채워 넣는다 (부모 → 자식 방향)."""
    for child in node.children:
        parent_link = f"[[{moc_link_target(node, output_root)}|{node.title}]]"

        if child.is_folder:
            target_file = child.abs_path / "_MOC_.md"
        else:
            target_file = child.abs_path

        if target_file.exists():
            content = target_file.read_text(encoding="utf-8")
            # "backlinks:" 다음 빈 상태에 삽입
            content = content.replace(
                "backlinks:\n",
                f'backlinks:\n  - "{parent_link}"\n',
                1,
            )
            target_file.write_text(content, encoding="utf-8")

        # 재귀
        _fill_backlinks(child, node_map, output_root)


# ─── CLI ─────────────────────────────────────────────────────────────────────

def print_tree(node: PageNode, indent: int = 0):
    marker = "📁" if node.is_folder else "📄"
    print(f"{'  ' * indent}{marker} {node.title}")
    for child in node.children:
        print_tree(child, indent + 1)


def main():
    parser = argparse.ArgumentParser(
        description="Notion 공개 페이지 → 구조화 Markdown 출력기",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
예시:
  python notion_crawler.py https://www.notion.so/X-1-2f55d1fb528c8059ad52f8bc867c571d \\
    --output ./output --tags 강의,vibe코딩

  python notion_crawler.py https://gymcoding.notion.site/Claude-Code-with-AI-24c6a10d310b8077b064eca98557a416 \\
    --output ./output --tags 강의,claude-code --no-download
""",
    )
    parser.add_argument("url", help="Notion 페이지 URL")
    parser.add_argument(
        "--output", "-o", default=".", help="출력 디렉터리 (기본: 현재 디렉터리)"
    )
    parser.add_argument(
        "--tags", "-t", default="", help="frontmatter 태그 (쉼표 구분)"
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="이미지/파일 에셋 다운로드 생략 (URL 참조만 유지)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="파일 미작성 – 수집 결과 트리 출력만",
    )
    parser.add_argument(
        "--save-raw",
        metavar="PATH",
        default="",
        help="첫 번째 API 응답 JSON을 지정 파일에 저장 (이미지/구조 디버깅용)",
    )
    args = parser.parse_args()

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    output_root = Path(args.output).resolve()
    save_raw_path = Path(args.save_raw) if args.save_raw else None

    print(f"\n[1/4] pageId 추출: {args.url}", file=sys.stderr)
    page_id = extract_page_id(args.url)
    print(f"      pageId = {page_id}", file=sys.stderr)

    print(f"\n[2/4] 블록 수집 중...", file=sys.stderr)
    all_blocks = collect_all_blocks(page_id, save_raw=save_raw_path)
    print(f"      수집 블록 수: {len(all_blocks)}", file=sys.stderr)

    print(f"\n[3/4] 페이지 트리 구성 중...", file=sys.stderr)
    root_node = build_page_tree(page_id, all_blocks)
    if root_node is None:
        print("오류: 페이지 트리를 구성할 수 없습니다.", file=sys.stderr)
        sys.exit(1)

    assign_paths(root_node, output_root, 0)
    print_tree(root_node)

    if args.dry_run:
        print("\n[dry-run] 파일 미작성. 완료.")
        return

    print(f"\n[4/4] 파일 출력 중 → {output_root}", file=sys.stderr)
    output_root.mkdir(parents=True, exist_ok=True)
    write_tree(root_node, all_blocks, output_root, tags, not args.no_download)

    out_dir = root_node.abs_path
    print(f"\n완료! 출력 경로: {out_dir}", file=sys.stderr)


if __name__ == "__main__":
    main()
