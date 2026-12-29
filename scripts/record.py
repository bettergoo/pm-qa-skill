#!/usr/bin/env python3
"""pm-qa single-step Q&A recording script (stdlib only).

Appends a Q&A entry to 10 问答/<模块名>.md, optionally copying and embedding
local screenshots with Obsidian thumbnail width syntax, and verifies written
files in one invocation. Also supports listing existing module names to avoid
near-duplicate module files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


DEFAULT_IMAGE_WIDTH = 240
DEFAULT_ATTACHMENT_DIR = "99-Attaches"
QA_DIR_NAME = "10 问答"
KNOWN_ATTACHMENT_DIRS = (
    "99-Attaches",
    "99 附件",
    "Attachments",
    "attachments",
    "assets",
)
ILLEGAL_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
MULTI_DASH_RE = re.compile(r"-{2,}")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RecordError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _config_path() -> Path:
    home = os.environ.get("HOME") or os.environ.get("USERPROFILE")
    base = Path(home) if home else Path.home()
    return base / ".pm-qa" / "config.json"


def _load_config() -> dict[str, Any]:
    cfg_path = _config_path()
    if not cfg_path.exists():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RecordError("INVALID_CONFIG", f"配置文件无法解析: {cfg_path} ({exc})") from exc
    if not isinstance(data, dict):
        raise RecordError("INVALID_CONFIG", f"配置文件根节点必须为对象: {cfg_path}")
    return data


def _resolve_vault(explicit_vault: str | None, config: dict[str, Any]) -> Path:
    raw = explicit_vault or os.environ.get("PM_QA_VAULT") or config.get("vault")
    if not raw or not isinstance(raw, str):
        raise RecordError(
            "VAULT_NOT_CONFIGURED",
            "未找到可用的产品问答库配置（请先初始化，或通过 --vault / PM_QA_VAULT 指定）。",
        )
    vault = Path(os.path.expanduser(raw)).resolve()
    if not vault.exists() or not vault.is_dir():
        raise RecordError("VAULT_NOT_FOUND", f"知识库目录不存在或不是目录: {vault}")
    return vault


def _resolve_date(date_str: str | None, config: dict[str, Any]) -> str:
    if date_str:
        if not DATE_RE.match(date_str):
            raise RecordError("INVALID_DATE", f"日期格式必须为 YYYY-MM-DD: {date_str}")
        try:
            datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError as exc:
            raise RecordError("INVALID_DATE", f"无效日期: {date_str}") from exc
        return date_str
    tz_name = config.get("timeZone")
    if tz_name and isinstance(tz_name, str) and ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
        except Exception:
            pass
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _sanitize_module_name(raw_module: str | None) -> str:
    if not raw_module or not isinstance(raw_module, str):
        return "未分类"
    name = raw_module.strip()
    if name.lower().endswith(".md"):
        name = name[:-3].strip()
    name = ILLEGAL_FILENAME_RE.sub("-", name)
    name = re.sub(r"\s+", " ", name).strip("-. ")
    if not name or name in (".", ".."):
        return "未分类"
    return name[:60].rstrip("-. ") or "未分类"


def _resolve_module_note_path(vault: Path, module_name: str) -> tuple[Path, str]:
    clean_name = _sanitize_module_name(module_name)
    qa_dir = (vault / QA_DIR_NAME).resolve()
    note_path = (qa_dir / f"{clean_name}.md").resolve()
    try:
        note_path.relative_to(qa_dir)
    except ValueError as exc:
        raise RecordError("INVALID_MODULE", f"模块名非法: {module_name}") from exc
    return note_path, clean_name


def _resolve_attachment_dir(vault: Path, explicit_dir: str | None, config: dict[str, Any]) -> str:
    configured = explicit_dir or config.get("attachmentDir")
    if configured and isinstance(configured, str):
        cleaned = configured.strip().strip("/\\")
        if cleaned:
            candidate = (vault / cleaned).resolve()
            try:
                candidate.relative_to(vault)
            except ValueError as exc:
                raise RecordError("INVALID_ATTACHMENT_DIR", f"附件目录不能超出知识库范围: {configured}") from exc
            return Path(cleaned).as_posix()
    for name in KNOWN_ATTACHMENT_DIRS:
        if (vault / name).is_dir():
            return name
    return DEFAULT_ATTACHMENT_DIR


def _sanitize_slug(text: str, fallback: str = "image") -> str:
    cleaned = ILLEGAL_FILENAME_RE.sub("-", text.strip())
    cleaned = re.sub(r"\s+", "-", cleaned)
    cleaned = MULTI_DASH_RE.sub("-", cleaned).strip("-. ")
    if not cleaned:
        return fallback
    return cleaned[:48].rstrip("-. ") or fallback


def _resolve_image_width(explicit_width: Any, config: dict[str, Any]) -> int:
    raw = explicit_width if explicit_width is not None else config.get("imageWidth", DEFAULT_IMAGE_WIDTH)
    try:
        width = int(raw)
    except (TypeError, ValueError) as exc:
        raise RecordError("INVALID_IMAGE_WIDTH", f"无效的图片宽度: {raw}") from exc
    if width <= 0:
        raise RecordError("INVALID_IMAGE_WIDTH", f"图片宽度必须为正整数: {width}")
    return width


def _prepare_images(
    vault: Path,
    attach_rel_dir: str,
    date_str: str,
    images: list[dict[str, Any]],
    default_width: int,
) -> list[dict[str, Any]]:
    if not images:
        return []
    attach_dir = (vault / attach_rel_dir).resolve()
    results: list[dict[str, Any]] = []

    validated: list[tuple[Path, str, int]] = []
    for idx, item in enumerate(images, start=1):
        src_raw = item.get("src") or item.get("path")
        if not src_raw or not isinstance(src_raw, str):
            raise RecordError("INVALID_IMAGE", f"第 {idx} 张图片缺少路径")
        src = Path(os.path.expanduser(src_raw)).resolve()
        if not src.exists() or not src.is_file():
            raise RecordError("IMAGE_NOT_FOUND", f"源图片不存在或不可读: {src}")
        if src.stat().st_size <= 0:
            raise RecordError("EMPTY_IMAGE", f"源图片为空文件: {src}")
        topic = item.get("topic") or item.get("name") or src.stem
        width = _resolve_image_width(item.get("width"), {"imageWidth": default_width})
        validated.append((src, str(topic), width))

    attach_dir.mkdir(parents=True, exist_ok=True)

    slugs = [_sanitize_slug(topic, src.stem or "image") for src, topic, _ in validated]
    slug_totals: dict[str, int] = {}
    for slug in slugs:
        slug_totals[slug] = slug_totals.get(slug, 0) + 1
    slug_seen: dict[str, int] = {}

    for (src, _topic, width), slug in zip(validated, slugs):
        reused = False
        try:
            rel_inside = src.relative_to(attach_dir)
            dest = src
            rel_path = (Path(attach_rel_dir) / rel_inside).as_posix()
            reused = True
        except ValueError:
            ext = src.suffix or ".png"
            slug_seen[slug] = slug_seen.get(slug, 0) + 1
            if slug_totals[slug] > 1:
                base_name = f"{date_str}-{slug}-{slug_seen[slug]:02d}"
            else:
                base_name = f"{date_str}-{slug}"
            dest = attach_dir / f"{base_name}{ext}"
            counter = 2
            while dest.exists():
                dest = attach_dir / f"{base_name}-{counter:02d}{ext}"
                counter += 1
            shutil.copy2(src, dest)
            rel_path = (Path(attach_rel_dir) / dest.name).as_posix()

        if not dest.exists() or dest.stat().st_size <= 0:
            raise RecordError("IMAGE_VERIFY_FAILED", f"附件写入校验失败: {dest}")

        embed = f"![[{rel_path}|{width}]]"
        results.append(
            {
                "path": str(dest),
                "rel_path": rel_path,
                "embed": embed,
                "size": dest.stat().st_size,
                "reused": reused,
                "source": str(src),
            }
        )
    return results


def _inject_embeds(entry: str, attachments: list[dict[str, Any]]) -> str:
    if not attachments:
        return entry
    result = entry
    replaced_any = False
    for idx, att in enumerate(attachments, start=1):
        token = f"{{{{IMAGE_{idx}}}}}"
        if token in result:
            result = result.replace(token, att["embed"])
            replaced_any = True
    if "{{IMAGES}}" in result:
        block = "\n".join(att["embed"] for att in attachments)
        result = result.replace("{{IMAGES}}", block)
        replaced_any = True
    if not replaced_any:
        missing = [att["embed"] for att in attachments if att["embed"] not in result]
        if missing:
            lines = ["- 原图："] + [f"  {e}" for e in missing]
            result = result.rstrip() + "\n" + "\n".join(lines)
    return result


def _build_module_header(module_name: str, date_str: str) -> str:
    return (
        f"---\n"
        f"type: 产品问答\n"
        f"module: {module_name}\n"
        f"created: {date_str}\n"
        f"---\n\n"
        f"# {module_name}\n\n"
    )


def _sync_home_index(vault: Path, module_name: str) -> bool:
    """Ensure 首页.md has a wikilink to 10 问答/<module_name> under ## 产品模块导航."""
    home_path = vault / "首页.md"
    if not home_path.exists() or not home_path.is_file():
        return False
    text = home_path.read_text(encoding="utf-8")
    link_prefix = f"[[{QA_DIR_NAME}/{module_name}"
    if link_prefix in text:
        return False

    lines = text.splitlines()
    heading_idx = None
    for idx, line in enumerate(lines):
        if line.strip() == "## 产品模块导航":
            heading_idx = idx
            break
    if heading_idx is None:
        return False

    section_end = len(lines)
    for idx in range(heading_idx + 1, len(lines)):
        if lines[idx].startswith("## "):
            section_end = idx
            break

    link_line = f"- [[{QA_DIR_NAME}/{module_name}|{module_name}]]"
    placeholder_idx = None
    for idx in range(heading_idx + 1, section_end):
        if "暂无模块" in lines[idx]:
            placeholder_idx = idx
            break

    if placeholder_idx is not None:
        lines[placeholder_idx] = link_line
    else:
        insert_at = section_end
        while insert_at > heading_idx + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, link_line)

    new_text = "\n".join(lines) + "\n"
    home_path.write_text(new_text, encoding="utf-8")
    return True


def list_modules(explicit_vault: str | None) -> dict[str, Any]:
    config = _load_config()
    vault = _resolve_vault(explicit_vault, config)
    qa_dir = vault / QA_DIR_NAME
    modules: list[str] = []
    if qa_dir.exists() and qa_dir.is_dir():
        modules = sorted(p.stem for p in qa_dir.glob("*.md") if p.is_file())
    return {
        "ok": True,
        "vault": str(vault),
        "qa_dir": str(qa_dir),
        "modules": modules,
    }


def run_record(payload: dict[str, Any]) -> dict[str, Any]:
    config = _load_config()
    vault = _resolve_vault(payload.get("vault"), config)
    date_str = _resolve_date(payload.get("date"), config)
    entry_raw = payload.get("entry")
    if not entry_raw or not isinstance(entry_raw, str) or not entry_raw.strip():
        raise RecordError("EMPTY_ENTRY", "entry 不能为空")
    entry = entry_raw.strip()

    note_path, module_name = _resolve_module_note_path(vault, payload.get("module"))
    existed_before = note_path.exists()
    existing_text = note_path.read_text(encoding="utf-8") if existed_before else ""

    raw_images = payload.get("images") or []
    if not isinstance(raw_images, list):
        raise RecordError("INVALID_IMAGE", "images 必须为数组")
    allow_duplicate = bool(payload.get("allow_duplicate", False))

    # Check duplicate BEFORE copying any images to avoid orphan files on retry.
    has_image_placeholder = "{{IMAGES}}" in entry or "{{IMAGE_" in entry
    if existed_before and not allow_duplicate and not has_image_placeholder and entry in existing_text:
        return {
            "ok": True,
            "status": "duplicate_skipped",
            "vault": str(vault),
            "module": module_name,
            "note_path": str(note_path),
            "note_rel_path": note_path.relative_to(vault).as_posix(),
            "attachments": [],
        }

    default_width = _resolve_image_width(payload.get("image_width"), config)
    attachments: list[dict[str, Any]] = []
    if raw_images:
        attach_rel_dir = _resolve_attachment_dir(vault, payload.get("attachment_dir"), config)
        attachments = _prepare_images(vault, attach_rel_dir, date_str, raw_images, default_width)

    final_entry = _inject_embeds(entry, attachments)

    if existed_before and not allow_duplicate and final_entry in existing_text:
        return {
            "ok": True,
            "status": "duplicate_skipped",
            "vault": str(vault),
            "module": module_name,
            "note_path": str(note_path),
            "note_rel_path": note_path.relative_to(vault).as_posix(),
            "attachments": attachments,
        }

    note_path.parent.mkdir(parents=True, exist_ok=True)

    if not existed_before:
        if final_entry.startswith("# ") or final_entry.startswith("---\n"):
            content_to_write = final_entry + "\n"
            line_start = 1
        else:
            header = _build_module_header(module_name, date_str)
            content_to_write = header + final_entry + "\n"
            line_start = header.count("\n") + 1
        with open(note_path, "x", encoding="utf-8") as fh:
            fh.write(content_to_write)
        status = "created"
        line_end = content_to_write.count("\n")
    else:
        if not existing_text.strip():
            prefix = ""
            base_lines = existing_text.count("\n")
        elif existing_text.endswith("\n\n"):
            prefix = ""
            base_lines = existing_text.count("\n")
        elif existing_text.endswith("\n"):
            prefix = "\n"
            base_lines = existing_text.count("\n") + 1
        else:
            prefix = "\n\n"
            base_lines = existing_text.count("\n") + 2
        chunk = prefix + final_entry + "\n"
        with open(note_path, "a", encoding="utf-8") as fh:
            fh.write(chunk)
        status = "appended"
        line_start = base_lines + 1
        line_end = line_start + final_entry.count("\n")

    if not note_path.exists() or note_path.stat().st_size <= 0:
        raise RecordError("WRITE_VERIFY_FAILED", f"问答写入校验失败: {note_path}")
    if attachments:
        written = note_path.read_text(encoding="utf-8")
        for att in attachments:
            if att["embed"] not in written:
                raise RecordError("EMBED_VERIFY_FAILED", f"笔记中未找到预期图片嵌入: {att['embed']}")

    home_index_updated = _sync_home_index(vault, module_name)

    return {
        "ok": True,
        "status": status,
        "vault": str(vault),
        "module": module_name,
        "note_path": str(note_path),
        "note_rel_path": note_path.relative_to(vault).as_posix(),
        "line_start": line_start,
        "line_end": line_end,
        "attachments": attachments,
        "home_index_updated": home_index_updated,
    }


def _parse_args(argv: list[str]) -> tuple[str, dict[str, Any]]:
    parser = argparse.ArgumentParser(description="pm-qa single-step Q&A & screenshot recorder")
    parser.add_argument("--list-modules", action="store_true", help="List existing module names under 10 问答/")
    parser.add_argument("--json", dest="json_input", help="JSON payload string, or '-' to read JSON from stdin")
    parser.add_argument("--vault", help="Explicit vault path (overrides env/config)")
    parser.add_argument("--module", default="未分类", help="Product module name (file stem under 10 问答/)")
    parser.add_argument("--date", help="Record date in YYYY-MM-DD (defaults to local date)")
    parser.add_argument("--entry", help="Markdown Q&A entry text, or '-' to read from stdin")
    parser.add_argument("--attachment-dir", help="Relative attachment dir inside vault")
    parser.add_argument("--image-width", type=int, help="Default display width in px")
    parser.add_argument("--image", action="append", default=[], help="Local image path (repeatable)")
    parser.add_argument("--image-topic", action="append", default=[], help="Topic slug for each --image (repeatable)")
    parser.add_argument("--allow-duplicate", action="store_true")
    args = parser.parse_args(argv)

    if args.list_modules:
        return "list_modules", {"vault": args.vault}

    if args.json_input is not None:
        raw = sys.stdin.read() if args.json_input == "-" else args.json_input
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RecordError("INVALID_JSON", f"输入 JSON 无法解析: {exc}") from exc
        if not isinstance(data, dict):
            raise RecordError("INVALID_JSON", "输入 JSON 根节点必须是对象")
        return "record", data

    entry = sys.stdin.read() if args.entry == "-" else args.entry
    images: list[dict[str, Any]] = []
    for idx, img_path in enumerate(args.image):
        item: dict[str, Any] = {"src": img_path}
        if idx < len(args.image_topic) and args.image_topic[idx]:
            item["topic"] = args.image_topic[idx]
        images.append(item)

    return "record", {
        "vault": args.vault,
        "module": args.module,
        "date": args.date,
        "entry": entry,
        "attachment_dir": args.attachment_dir,
        "image_width": args.image_width,
        "images": images,
        "allow_duplicate": args.allow_duplicate,
    }


def main(argv: list[str] | None = None) -> int:
    try:
        action, payload = _parse_args(argv if argv is not None else sys.argv[1:])
        if action == "list_modules":
            result = list_modules(payload.get("vault"))
        else:
            result = run_record(payload)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except RecordError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": exc.message}, ensure_ascii=False))
        return 1
    except Exception as exc:  # pragma: no cover
        print(json.dumps({"ok": False, "code": "UNEXPECTED_ERROR", "message": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
