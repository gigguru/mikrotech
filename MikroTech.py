#!/usr/bin/env python3
import argparse
import configparser
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import uuid
import urllib.request
import zipfile
import time
from typing import Optional

UI_SCHEMA_VERSION = "1.0.0"
CONTROL_FILE_NAME = "engine_control.json"


class MikroTechError(Exception):
    pass


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def load_config(config_path: Path) -> dict:
    if not config_path.exists():
        raise MikroTechError(f"Config not found: {config_path}")

    parser = configparser.RawConfigParser()
    parser.read(config_path, encoding="utf-8")

    data = {}
    for section in parser.sections():
        data[section] = dict(parser.items(section))

    def parse_json_field(section: str, key: str, default):
        try:
            raw = parser.get(section, key)
        except Exception:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MikroTechError(f"Invalid JSON in [{section}] {key}: {exc}") from exc

    return {
        "raw": data,
        "general": parse_json_field("General", "config", {}),
        "tools": parse_json_field("Tool_List", "tools", []),
        "categories": parse_json_field("Tool_List", "categories", []),
        "presets": parse_json_field("Preset_List", "presets", []),
        "branding": parse_json_field("Branding", "branding", {}),
    }


def build_runtime_context(repo_root: Path, compat_mikrotech: bool) -> dict:
    runtime_root = repo_root / "MikroTech"
    reports_dir = runtime_root / "Reports"
    tools_dir = runtime_root / "Tools"
    queue_runtime_dir = runtime_root / "Runtime"
    queue_runtime_dir.mkdir(parents=True, exist_ok=True)

    ctx = {
        "repo_root": str(repo_root),
        "runtime_root": str(runtime_root),
        "mikrotech_root": str(runtime_root),
        "mikrotech_tools_dir": str(tools_dir),
        "mikrotech_reports_dir": str(reports_dir),
        "mikrotech_runtime_dir": str(queue_runtime_dir),
        "systemdrive": os.environ.get("SystemDrive", "C:"),
        "timestamp": dt.datetime.now().strftime("%Y%m%d_%H%M%S"),
        "cmd_output_path": str(queue_runtime_dir / "cmd_output.txt"),
        "report_path": str(reports_dir),
        "tools_dir_path": str(tools_dir),
    }

    if compat_mikrotech:
        ctx["mikrotech_root"] = str(runtime_root)

    return ctx


def resolve_tool_dir_name(tool_name: str) -> str:
    return "x64_" + tool_name.replace("/", "-").strip()


def replace_tokens(value: str, token_map: dict) -> str:
    out = value
    for key, token_value in token_map.items():
        out = out.replace(f"%{key}%", token_value)
    return out


def select_mode(tool: dict, mode_name: Optional[str]) -> dict:
    modes = tool.get("Modes", [])
    if not modes:
        raise MikroTechError(f"Tool '{tool.get('Name', '<unknown>')}' has no modes")

    if not mode_name:
        return modes[0]

    for m in modes:
        if m.get("name", "").lower() == mode_name.lower():
            return m
    raise MikroTechError(f"Mode '{mode_name}' not found for tool '{tool.get('Name')}'")


def find_tool_by_id(tools: list, tool_id: int) -> dict:
    for tool in tools:
        if int(tool.get("tool_id", -1)) == int(tool_id):
            return tool
    raise MikroTechError(f"Tool ID {tool_id} not found")


def find_tool_by_name(tools: list, name: str) -> dict:
    for tool in tools:
        if tool.get("Name", "").lower() == name.lower():
            return tool
    raise MikroTechError(f"Tool '{name}' not found")


def make_operation(repo_root: Path, context: dict, tool: dict, mode: dict) -> dict:
    tool_name = tool.get("Name", "Unknown Tool")
    tool_dir = Path(context["mikrotech_tools_dir"]) / resolve_tool_dir_name(tool_name)

    token_map = dict(context)
    token_map["tool_path"] = str(tool_dir)
    token_map["raw_report_path"] = str(Path(context["mikrotech_runtime_dir"]) / f"{uuid.uuid4().hex}_raw.txt")

    exe = mode.get("filepath64") or mode.get("filepath32") or ""
    cmd_args = mode.get("cmd_args") or ""

    resolved_exe = replace_tokens(exe, token_map)
    resolved_args = replace_tokens(cmd_args, token_map)

    return {
        "operation_id": str(uuid.uuid4()),
        "tool_id": tool.get("tool_id"),
        "tool_name": tool_name,
        "mode": mode.get("name", "Automated"),
        "command": resolved_exe,
        "args": resolved_args,
        "working_dir": str(repo_root),
        "status": "queued",
        "queued_at": now_iso(),
    }


def create_queue_run(source: str, operations: list) -> dict:
    return {
        "queue_id": str(uuid.uuid4()),
        "source": source,
        "created_at": now_iso(),
        "status": "queued",
        "operations": operations,
    }


def save_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def append_log(log_path: Path, line: str):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def append_ui_event(runtime_dir: Path, event_type: str, payload: dict):
    events_path = runtime_dir / "ui_events.jsonl"
    event = {
        "schema_version": UI_SCHEMA_VERSION,
        "ts": now_iso(),
        "event": event_type,
        "payload": payload,
    }
    with events_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")

def read_engine_control_action(runtime_dir: Path) -> Optional[str]:
    f = runtime_dir / CONTROL_FILE_NAME
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        action = (data.get("action") or "").strip().lower()
        f.unlink(missing_ok=True)
        return action or None
    except Exception:
        return None


def write_ui_state(runtime_dir: Path, state: dict):
    payload = dict(state)
    payload["schema_version"] = UI_SCHEMA_VERSION
    save_json(runtime_dir / "ui_state.json", payload)


def run_operation(op: dict, dry_run: bool) -> dict:
    op = dict(op)
    op["started_at"] = now_iso()
    op["status"] = "running"

    command = [op["command"]]
    if op.get("args"):
        command.extend(shlex.split(op["args"], posix=False))

    if dry_run:
        op["status"] = "success"
        op["exit_code"] = 0
        op["ended_at"] = now_iso()
        op["dry_run"] = True
        return op

    try:
        proc = subprocess.run(
            command,
            cwd=op.get("working_dir") or None,
            capture_output=True,
            text=True,
            check=False,
        )
        op["exit_code"] = proc.returncode
        op["stdout"] = proc.stdout[-4000:]
        op["stderr"] = proc.stderr[-4000:]
        op["status"] = "success" if proc.returncode == 0 else "failed"
    except FileNotFoundError as exc:
        op["exit_code"] = 127
        op["stderr"] = str(exc)
        op["status"] = "failed"

    op["ended_at"] = now_iso()
    return op


def execute_queue(runtime_dir: Path, queue: dict, dry_run: bool) -> dict:
    queue = dict(queue)
    log_path = runtime_dir / "operations.log"

    queue["status"] = "running"
    queue["started_at"] = now_iso()
    save_json(runtime_dir / "queue_state.json", queue)
    write_ui_state(
        runtime_dir,
        {
            "status": "running",
            "queue_id": queue["queue_id"],
            "operations_total": len(queue.get("operations", [])),
            "operations_done": 0,
            "current_operation": None,
            "missing_tools_gate": None,
        },
    )
    append_ui_event(runtime_dir, "queue_started", {"queue_id": queue["queue_id"], "operations_total": len(queue.get("operations", []))})

    updated_ops = []
    stop_requested = False
    for op in queue.get("operations", []):
        if stop_requested:
            op2 = dict(op)
            op2["status"] = "canceled"
            op2["queued_at"] = op2.get("queued_at", now_iso())
            updated_ops.append(op2)
            continue

        append_ui_event(runtime_dir, "operation_started", {"operation_id": op["operation_id"], "tool_name": op["tool_name"], "mode": op["mode"]})
        append_log(log_path, f"[{now_iso()}] START {op['tool_name']} ({op['mode']})")
        if dry_run:
            action = read_engine_control_action(runtime_dir)
            if action == "skip":
                result = dict(op)
                result["started_at"] = now_iso()
                result["ended_at"] = now_iso()
                result["status"] = "skipped"
                result["exit_code"] = 0
            elif action == "stop":
                result = dict(op)
                result["started_at"] = now_iso()
                result["ended_at"] = now_iso()
                result["status"] = "canceled"
                result["exit_code"] = 0
                stop_requested = True
            else:
                result = run_operation(op, dry_run=dry_run)
        else:
            result = dict(op)
            result["started_at"] = now_iso()
            result["status"] = "running"
            cmd = [result["command"]]
            if result.get("args"):
                cmd.extend(shlex.split(result["args"], posix=False))
            try:
                proc = subprocess.Popen(cmd, cwd=result.get("working_dir") or None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                while True:
                    rc = proc.poll()
                    action = read_engine_control_action(runtime_dir)
                    if action == "skip":
                        proc.terminate()
                        result["status"] = "skipped"
                        result["exit_code"] = 0
                        break
                    if action == "stop":
                        proc.terminate()
                        result["status"] = "canceled"
                        result["exit_code"] = 0
                        stop_requested = True
                        break
                    if rc is not None:
                        out, err = proc.communicate(timeout=1)
                        result["stdout"] = (out or "")[-4000:]
                        result["stderr"] = (err or "")[-4000:]
                        result["exit_code"] = rc
                        result["status"] = "success" if rc == 0 else "failed"
                        break
                    time.sleep(0.3)
            except FileNotFoundError as exc:
                result["exit_code"] = 127
                result["stderr"] = str(exc)
                result["status"] = "failed"
            result["ended_at"] = now_iso()

        updated_ops.append(result)
        append_ui_event(
            runtime_dir,
            "operation_finished",
            {
                "operation_id": result["operation_id"],
                "tool_name": result["tool_name"],
                "status": result["status"],
                "exit_code": result.get("exit_code"),
            },
        )
        append_log(log_path, f"[{now_iso()}] END {op['tool_name']} status={result['status']} code={result.get('exit_code')}")
        queue["operations"] = updated_ops
        save_json(runtime_dir / "queue_state.json", queue)
        done = sum(1 for x in updated_ops if x.get("status") in {"success", "failed", "skipped", "canceled"})
        current = next((x for x in queue.get("operations", []) if x.get("status") == "running"), None)
        write_ui_state(
            runtime_dir,
            {
                "status": "running",
                "queue_id": queue["queue_id"],
                "operations_total": len(queue.get("operations", [])),
                "operations_done": done,
                "current_operation": current["operation_id"] if current else None,
                "missing_tools_gate": None,
            },
        )

    queue["operations"] = updated_ops
    queue["ended_at"] = now_iso()
    if any(o.get("status") == "canceled" for o in updated_ops):
        queue["status"] = "canceled"
    else:
        queue["status"] = "success" if all(o.get("status") == "success" for o in updated_ops) else "failed"
    save_json(runtime_dir / "queue_state.json", queue)
    save_json(runtime_dir / f"queue_run_{queue['queue_id']}.json", queue)
    write_ui_state(
        runtime_dir,
        {
            "status": queue["status"],
            "queue_id": queue["queue_id"],
            "operations_total": len(queue.get("operations", [])),
            "operations_done": len(queue.get("operations", [])),
            "current_operation": None,
            "missing_tools_gate": None,
        },
    )
    append_ui_event(runtime_dir, "queue_finished", {"queue_id": queue["queue_id"], "status": queue["status"]})
    return queue


def load_queue_input(input_path: Path, repo_root: Path) -> dict:
    if not input_path.exists():
        raise MikroTechError(f"Queue input not found: {input_path}")
    try:
        payload = json.loads(input_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MikroTechError(f"Invalid JSON in queue input: {exc}") from exc

    if not isinstance(payload, dict):
        raise MikroTechError("Queue input must be a JSON object")

    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise MikroTechError("Queue input must include non-empty 'operations' array")

    normalized_ops = []
    for idx, op in enumerate(ops, start=1):
        if not isinstance(op, dict):
            raise MikroTechError(f"Operation #{idx} must be an object")
        cmd = op.get("command")
        if not cmd or not isinstance(cmd, str):
            raise MikroTechError(f"Operation #{idx} missing string 'command'")

        normalized_ops.append(
            {
                "operation_id": str(op.get("operation_id") or uuid.uuid4()),
                "tool_id": op.get("tool_id"),
                "tool_name": op.get("tool_name") or f"Operation {idx}",
                "mode": op.get("mode") or "Custom",
                "command": cmd,
                "args": op.get("args") or "",
                "working_dir": op.get("working_dir") or str(repo_root),
                "status": "queued",
                "queued_at": now_iso(),
            }
        )

    return {
        "queue_id": str(payload.get("queue_id") or uuid.uuid4()),
        "source": payload.get("source") or "external_queue_json",
        "created_at": now_iso(),
        "status": "queued",
        "operations": normalized_ops,
    }


def ensure_parent(path_str: str):
    Path(path_str).parent.mkdir(parents=True, exist_ok=True)


def download_file(url: str, dest: Path):
    ensure_parent(str(dest))
    urllib.request.urlretrieve(url, str(dest))

def is_compatible_with_mikrotech(file_path: Path) -> bool:
    # Phase-1 compatibility gate:
    # - executable and script payloads are considered compatible if present and non-empty
    # - add stronger signature/hash verification in a later phase
    try:
        if not file_path.exists() or file_path.stat().st_size <= 0:
            return False
        if file_path.suffix.lower() in {".exe", ".py", ".ps1", ".cmd", ".bat", ".dll", ".zip"}:
            return True
        return True
    except Exception:
        return False


def maybe_extract_zip(zip_path: Path, target_dir: Path):
    if not zip_path.exists() or zip_path.suffix.lower() != ".zip":
        return
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(str(target_dir))


def is_platform_native_windows_dependency(dep_path: str) -> bool:
    p = (dep_path or "").replace("\\", "/").lower()
    return p.startswith("c:/windows/system32/")


def update_tools_dependencies(tools: list, context: dict, dry_run: bool) -> dict:
    runtime_dir = Path(context["mikrotech_runtime_dir"])
    progress_file = runtime_dir / "update_tools_last_run.json"
    temp_dir = Path(context["mikrotech_root"]) / "Temp"
    downloads_dir = runtime_dir / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)

    total_deps = sum(len(t.get("Dependencies", [])) for t in tools)
    summary = {
        "schema_version": UI_SCHEMA_VERSION,
        "status": "running",
        "checked": 0,
        "total": total_deps,
        "downloaded": 0,
        "extracted": 0,
        "skipped": 0,
        "errors": 0,
        "items": [],
        "progress_percent": 0,
        "current_tool": None,
    }
    save_json(progress_file, summary)

    for tool in tools:
        ctrl = read_engine_control_action(runtime_dir)
        if ctrl == "cancel_update":
            summary["status"] = "canceled"
            summary["progress_percent"] = int((summary["checked"] / max(summary["total"], 1)) * 100)
            save_json(progress_file, summary)
            return summary
        tname = tool.get("Name", "Unknown Tool")
        summary["current_tool"] = tname
        token_map = dict(context)
        token_map["tool_path"] = str(Path(context["mikrotech_tools_dir"]) / resolve_tool_dir_name(tname))

        for dep in tool.get("Dependencies", []):
            summary["checked"] += 1
            dep_path = replace_tokens(dep.get("filepath64") or dep.get("filepath32") or "", token_map).replace("\\", "/")
            dep_url = dep.get("download_64url") or dep.get("download_32url") or ""
            dl_path = replace_tokens(dep.get("download_filepath64") or dep.get("download_filepath32") or "", token_map).replace("\\", "/")
            required = bool(dep.get("required", False))

            if not dep_path:
                summary["skipped"] += 1
                summary["progress_percent"] = int((summary["checked"] / max(summary["total"], 1)) * 100)
                save_json(progress_file, summary)
                continue

            target = Path(dep_path)
            if target.exists():
                summary["skipped"] += 1
                summary["progress_percent"] = int((summary["checked"] / max(summary["total"], 1)) * 100)
                save_json(progress_file, summary)
                continue

            item = {"tool": tname, "target": dep_path, "url": dep_url, "required": required}

            if not dep_url:
                if is_platform_native_windows_dependency(dep_path):
                    item["status"] = "native_windows_dependency"
                    item["note"] = "OS-native dependency resolved on target Windows host at runtime."
                    summary["skipped"] += 1
                else:
                    item["status"] = "missing_url"
                    summary["errors"] += 1 if required else 0
                summary["items"].append(item)
                summary["progress_percent"] = int((summary["checked"] / max(summary["total"], 1)) * 100)
                save_json(progress_file, summary)
                continue

            final_dest = Path(dl_path) if dl_path else (downloads_dir / Path(dep_url).name)
            staged_dest = temp_dir / final_dest.name

            if dry_run:
                item["status"] = "would_download"
                item["download_to"] = str(staged_dest)
                item["final_target"] = str(final_dest)
                summary["items"].append(item)
                summary["progress_percent"] = int((summary["checked"] / max(summary["total"], 1)) * 100)
                save_json(progress_file, summary)
                continue

            try:
                download_file(dep_url, staged_dest)
                summary["downloaded"] += 1
                item["download_to"] = str(staged_dest)
                item["final_target"] = str(final_dest)

                if staged_dest.suffix.lower() == ".zip":
                    extract_dir = temp_dir / (staged_dest.stem + "_extract")
                    maybe_extract_zip(staged_dest, extract_dir)
                    summary["extracted"] += 1
                    item["extracted_to"] = str(extract_dir)
                    # if dependency expects a concrete file, try to locate it in extracted folder
                    if final_dest.suffix:
                        matches = list(extract_dir.rglob(final_dest.name))
                        candidate = matches[0] if matches else None
                    else:
                        candidate = None
                else:
                    candidate = staged_dest

                candidate = candidate or staged_dest
                if not is_compatible_with_mikrotech(candidate):
                    item["status"] = "incompatible"
                    item["warning"] = "The new version is not compatible with MikroTech and will not be updated, so you may continue using the outdated version."
                    summary["errors"] += 1 if required else 0
                else:
                    ensure_parent(str(final_dest))
                    if candidate != final_dest:
                        final_dest.write_bytes(candidate.read_bytes())
                    item["status"] = "updated"
            except Exception as exc:
                item["status"] = "error"
                item["error"] = str(exc)
                summary["errors"] += 1

            summary["items"].append(item)
            summary["progress_percent"] = int((summary["checked"] / max(summary["total"], 1)) * 100)
            save_json(progress_file, summary)

    summary["status"] = "complete"
    summary["progress_percent"] = 100
    save_json(progress_file, summary)
    return summary


def collect_missing_required_dependencies(tools: list, context: dict) -> list:
    missing = []
    for tool in tools:
        tname = tool.get("Name", "Unknown Tool")
        token_map = dict(context)
        token_map["tool_path"] = str(Path(context["mikrotech_tools_dir"]) / resolve_tool_dir_name(tname))
        for dep in tool.get("Dependencies", []):
            if not bool(dep.get("required", False)):
                continue
            dep_path = replace_tokens(dep.get("filepath64") or dep.get("filepath32") or "", token_map).replace("\\", "/")
            if not dep_path:
                continue
            if is_platform_native_windows_dependency(dep_path) and sys.platform != "win32":
                continue
            if not Path(dep_path).exists():
                missing.append({"tool": tname, "path": dep_path})
    return missing


def prompt_update_or_close(missing: list, runtime_dir: Path) -> str:
    print("Updates are available. Some required tool files are missing.")
    print(f"Missing required files: {len(missing)}")
    for item in missing[:15]:
        print(f"- {item['tool']}: {item['path']}")
    if len(missing) > 15:
        print(f"... and {len(missing) - 15} more")
    print("")
    print("Type 'Update' to download missing tools now, or 'Close' to continue with available tools only.")
    write_ui_state(
        runtime_dir,
        {
            "status": "precheck_missing_tools",
            "queue_id": None,
            "operations_total": 0,
            "operations_done": 0,
            "current_operation": None,
            "missing_tools_gate": {"state": "open", "missing_count": len(missing)},
        },
    )
    append_ui_event(runtime_dir, "missing_tools_gate_opened", {"missing_count": len(missing)})
    choice = input("> ").strip().lower()
    decision = "update" if choice == "update" else "close"
    append_ui_event(runtime_dir, "missing_tools_gate_decision", {"decision": decision})
    return decision


def main():
    ap = argparse.ArgumentParser(description="MikroTech Phase 1 queue runner scaffold")
    ap.add_argument("--config", default="MikroTech/Config/MikroTech_config.ini", help="Path to MikroTech config ini")
    ap.add_argument("--compat-mikrotech", action="store_true", help="Enable MikroTech legacy compatibility aliases")
    ap.add_argument("--dry-run", action="store_true", help="Do not execute commands; only simulate queue flow")

    sub = ap.add_subparsers(dest="action", required=True)

    sub.add_parser("list-tools", help="List available tools")
    sub.add_parser("list-presets", help="List available presets")

    p_tool = sub.add_parser("run-tool", help="Run a single tool")
    p_tool.add_argument("--tool-name")
    p_tool.add_argument("--tool-id", type=int)
    p_tool.add_argument("--mode", help="Mode name (defaults to first mode)")

    p_preset = sub.add_parser("run-preset", help="Run a preset as queued operations")
    p_preset.add_argument("--preset-name")
    p_preset.add_argument("--preset-id", type=int)

    p_queue = sub.add_parser("run-queue", help="Run exact ordered queue from JSON input")
    p_queue.add_argument("--input", required=True, help="Path to queue JSON file")
    sub.add_parser("update-tools", help="Download/extract missing tool dependencies from configured URLs")

    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parent
    cfg = load_config((repo_root / args.config).resolve())
    ctx = build_runtime_context(repo_root, compat_mikrotech=args.compat_mikrotech)

    tools = cfg["tools"]
    presets = cfg["presets"]

    if args.action in {"run-tool", "run-preset", "run-queue"}:
        missing = collect_missing_required_dependencies(tools, ctx)
        if missing:
            decision = prompt_update_or_close(missing, Path(ctx["mikrotech_runtime_dir"]))
            if decision == "update":
                result = update_tools_dependencies(tools, ctx, dry_run=False)
                save_json(Path(ctx["mikrotech_runtime_dir"]) / "update_tools_last_run.json", result)
                append_ui_event(Path(ctx["mikrotech_runtime_dir"]), "update_tools_finished", {"errors": result.get("errors", 0), "downloaded": result.get("downloaded", 0)})
            else:
                print("Continuing with available tools only.")
                append_ui_event(Path(ctx["mikrotech_runtime_dir"]), "continuing_available_only", {"missing_count": len(missing)})

    if args.action == "list-tools":
        for t in tools:
            print(f"{t.get('tool_id')}: {t.get('Name')}")
        return

    if args.action == "list-presets":
        for p in presets:
            print(f"{p.get('id')}: {p.get('Name')}")
        return

    if args.action == "run-tool":
        if not args.tool_name and args.tool_id is None:
            raise MikroTechError("Provide --tool-name or --tool-id")
        tool = find_tool_by_name(tools, args.tool_name) if args.tool_name else find_tool_by_id(tools, args.tool_id)
        mode = select_mode(tool, args.mode)
        op = make_operation(repo_root, ctx, tool, mode)
        queue = create_queue_run("single_tool", [op])

    elif args.action == "run-preset":
        if not args.preset_name and args.preset_id is None:
            raise MikroTechError("Provide --preset-name or --preset-id")

        preset = None
        for p in presets:
            if args.preset_name and p.get("Name", "").lower() == args.preset_name.lower():
                preset = p
                break
            if args.preset_id is not None and int(p.get("id", -1)) == int(args.preset_id):
                preset = p
                break
        if preset is None:
            raise MikroTechError("Preset not found")

        ops = []
        for entry in preset.get("preset_entries", []):
            tool = find_tool_by_id(tools, entry.get("tool_id"))
            mode_name = entry.get("mode_name")
            try:
                mode = select_mode(tool, mode_name)
            except MikroTechError:
                mode = select_mode(tool, None)
            ops.append(make_operation(repo_root, ctx, tool, mode))
        queue = create_queue_run("preset", ops)
    elif args.action == "run-queue":
        queue = load_queue_input((repo_root / args.input).resolve(), repo_root)
    elif args.action == "update-tools":
        result = update_tools_dependencies(tools, ctx, dry_run=args.dry_run)
        Path(ctx["mikrotech_runtime_dir"]).mkdir(parents=True, exist_ok=True)
        save_json(Path(ctx["mikrotech_runtime_dir"]) / "update_tools_last_run.json", result)
        print(json.dumps(result, indent=2))
        return
    else:
        raise MikroTechError(f"Unsupported action: {args.action}")

    runtime_dir = Path(ctx["mikrotech_runtime_dir"])
    result = execute_queue(runtime_dir, queue, dry_run=args.dry_run)
    print(json.dumps({"queue_id": result["queue_id"], "status": result["status"], "operations": len(result.get("operations", []))}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except MikroTechError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)
