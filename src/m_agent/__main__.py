"""Command-line entry point for M-Agent v1."""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
import sys

from m_agent.adapters import LabConfig
from m_agent.chat import run_desktop_chat
from m_agent.lab import LabServer, LabSession
from m_agent.profiles import ProfileManager


def _pick_env_arg(args: argparse.Namespace) -> str:
    val = getattr(args, "name", None) or getattr(args, "env_name", None)
    return str(val or "").strip()


def _print_env_list(pm: ProfileManager) -> None:
    items = pm.list_envs()
    print(f"存档根目录：{pm.envs_dir}")
    print("# 标记 * 为 chat 默认激活档位（lab 默认使用 lab 沙盒档）")
    for info in items:
        mark = "*" if info.active else " "
        extra = f"  [{info.description}]" if info.description else ""
        persona_flag = "有" if info.has_persona else "-"
        print(
            f"{mark} {info.name:<16}  记忆={info.memory_count:<4}  归档={info.archive_count:<4}  "
            f"会话={info.session_count:<4}  人格={persona_flag:<2}  {info.path}{extra}"
        )


def _handle_env_command(args: argparse.Namespace) -> int:
    pm = ProfileManager(args.data_root)
    action = getattr(args, "env_action", None) or "list"
    try:
        if action in ("list", "ls"):
            _print_env_list(pm)
            return 0

        if action == "create":
            name = _pick_env_arg(args)
            if not name:
                print("错误：请指定要创建的档位名称（例如：env create work）", file=sys.stderr)
                return 2
            info = pm.create_env(name, clone_from=args.clone, description=args.desc or "")
            if args.activate:
                info = pm.set_active_env(info.name)
            suffix = "（已设为激活档位）" if info.active else ""
            cloned = f"（克隆自 {info.cloned_from}）" if info.cloned_from else ""
            print(f"已创建档位：{info.name}{cloned}{suffix} -> {info.path}")
            return 0

        if action in ("activate", "use"):
            name = _pick_env_arg(args)
            if not name:
                print("错误：请指定要激活的档位名称（例如：env activate work）", file=sys.stderr)
                return 2
            info = pm.set_active_env(name)
            print(f"已切换默认激活档位：{info.name} -> {info.path}")
            return 0

        if action in ("remove", "rm", "delete"):
            name = _pick_env_arg(args)
            if not name:
                print("错误：请指定要删除的档位名称（例如：env remove exp1）", file=sys.stderr)
                return 2
            removed = pm.remove_env(name)
            if not removed:
                print(f"未找到档位：{name}", file=sys.stderr)
                return 1
            print(f"已删除档位：{name}（当前激活档位：{pm.get_active_env()}）")
            return 0

        if action in ("reset", "clear"):
            name = _pick_env_arg(args)
            if not name:
                print("错误：请指定要清空的档位名称（例如：env reset lab）", file=sys.stderr)
                return 2
            info = pm.reset_env(name)
            print(f"已清空档位记忆与会话：{info.name}（保留自定义轨道与 env.json）")
            return 0

        if action == "info":
            name = _pick_env_arg(args) or pm.get_active_env()
            pm.ensure_default_envs()
            info = pm.get_env_info(name, _active_name=pm.get_active_env())
            print(f"名称：    {info.name}{' *' if info.active else ''}")
            print(f"路径：    {info.path}")
            print(f"描述：    {info.description or '-'}")
            print(f"创建时间：{info.created_at or '-'}")
            print(f"克隆来源：{info.cloned_from or '-'}")
            print(f"记忆条数：{info.memory_count}")
            print(f"归档条数：{info.archive_count}")
            print(f"会话记录：{info.session_count}")
            p_path = pm.persona_path(name)
            if info.has_persona:
                print(f"人格设定：已配置 ({p_path})")
            else:
                print("人格设定：未配置（默认中性）")
            return 0

        if action == "persona":
            mutating = sum(
                1 for flag in (args.set_text is not None, args.file_path is not None, bool(args.clear)) if flag
            )
            if mutating > 1:
                print("错误：--set、--file、--clear 不能同时使用", file=sys.stderr)
                return 2
            pm.ensure_default_envs()
            name = _pick_env_arg(args) or pm.get_active_env()
            if args.clear:
                removed = pm.clear_persona(name)
                print(f"已清空档位 [{name}] 的人格提示词" if removed else f"档位 [{name}] 当前未设置人格提示词")
                return 0
            if args.file_path is not None:
                src = Path(args.file_path)
                if not src.is_file():
                    print(f"错误：找不到文件 {src}", file=sys.stderr)
                    return 1
                content = src.read_text(encoding="utf-8-sig")
                target = pm.set_persona(name, content)
                print(f"已导入人格提示词到档位 [{name}]：{target}")
                return 0
            if args.set_text is not None:
                target = pm.set_persona(name, args.set_text)
                if args.set_text.strip():
                    print(f"已写入档位 [{name}] 的人格提示词：{target}")
                else:
                    print(f"已清空档位 [{name}] 的人格提示词")
                return 0
            text = pm.get_persona(name)
            target = pm.persona_path(name)
            print(f"档位：{name}  文件：{target}")
            if text:
                print("-" * 40)
                print(text)
            else:
                print("（当前未设置独立人格提示词，使用默认中性意识流；可直接编辑该路径或用 --set / --file 设置）")
            return 0

        print(f"未知 env 子命令：{action}", file=sys.stderr)
        return 2
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


async def _run_lab(args: argparse.Namespace) -> int:
    cfg = LabConfig.load(args.env)
    if args.data_dir:
        session = await LabSession.create(
            cfg,
            backend=args.backend,
            memory=args.memory,
            data_dir=args.data_dir,
        )
        profile_line = f"  数据目录：  {args.data_dir}\n"
    else:
        pm = ProfileManager(args.data_root)
        info = pm.resolve_for_lab(args.env_name)
        session = await LabSession.create(
            cfg,
            backend=args.backend,
            memory=args.memory,
            data_dir=info.path,
            profile_name=info.name,
            shared_gmail_dir=pm.shared_gmail_dir,
        )
        profile_line = f"  存档环境：  {info.name} ({info.path})\n"
    server = LabServer(session, host=args.host, port=args.port)
    await server.start()
    url = f"http://{args.host}:{server.bound_port}"
    print(f"M-Agent v1 实验台已启动：{url}", flush=True)
    print(
        f"{profile_line}"
        f"  意识流后端：{session.state_snapshot()['backend_label']}\n"
        f"  记忆后端：  {session.state_snapshot()['memory_label']}",
        flush=True,
    )
    try:
        await server.serve_forever()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await server.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="m-agent", description="M-Agent v1 runtime CLI")
    sub = parser.add_subparsers(dest="command")

    p_lab = sub.add_parser("lab", help="启动本地 Web 实验台（实时观测 Python 内核）")
    p_lab.add_argument("--host", default="127.0.0.1", help="绑定地址（默认 127.0.0.1）")
    p_lab.add_argument("--port", type=int, default=8765, help="端口（默认 8765）")
    p_lab.add_argument("--backend", choices=["template", "llm"], default="template", help="意识流后端")
    p_lab.add_argument("--memory", choices=["embedding", "keyword"], default=None, help="记忆后端（默认自动选择）")
    p_lab.add_argument("--env", default=".env", help=".env 配置文件路径")
    p_lab.add_argument("-n", "--env-name", default=None, help="指定运行的存档环境名（默认 lab 沙盒档）")
    p_lab.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")
    p_lab.add_argument("--data-dir", default=None, help="直接指定单目录路径（覆盖多档模式）")

    p_chat = sub.add_parser("chat", help="启动独立桌面聊天窗口")
    p_chat.add_argument("--backend", choices=["auto", "llm", "template"], default="auto", help="意识流后端（默认 auto）")
    p_chat.add_argument("--memory", choices=["embedding", "keyword"], default=None, help="记忆后端（默认自动选择）")
    p_chat.add_argument("--env", default=".env", help=".env 配置文件路径")
    p_chat.add_argument("-n", "--env-name", default=None, help="指定运行的存档环境名（默认使用当前 activate 的档，初始为 main）")
    p_chat.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")
    p_chat.add_argument("--data-dir", default=None, help="直接指定单目录路径（覆盖多档模式）")
    p_chat.add_argument("--host", default="127.0.0.1", help="后台实验台绑定地址（默认 127.0.0.1）")
    p_chat.add_argument("--lab-port", type=int, default=8765, help="后台实验台端口（默认 8765）")
    p_chat.add_argument("--no-lab", action="store_true", help="不启动后台 Web 实验台")
    p_chat.add_argument("--random-env", action="store_true", help="启用随机环境事件（聊天模式默认关闭）")

    p_env = sub.add_parser("env", help="管理隔离的存档环境（类似 conda 环境）")
    env_sub = p_env.add_subparsers(dest="env_action")

    p_env_list = env_sub.add_parser("list", aliases=["ls"], help="列出所有存档环境")
    p_env_list.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_env_create = env_sub.add_parser("create", help="创建新存档环境（可从已有档克隆）")
    p_env_create.add_argument("name", nargs="?", default=None, help="新档位名称")
    p_env_create.add_argument("-n", "--env-name", default=None, help="新档位名称（可选 -n 写法）")
    p_env_create.add_argument("--clone", default=None, help="克隆源档位名称（仅复制 memory/ 和 tracks/）")
    p_env_create.add_argument("--desc", default="", help="档位说明")
    p_env_create.add_argument("--activate", action="store_true", help="创建后设为 chat 默认激活档位")
    p_env_create.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_env_act = env_sub.add_parser("activate", aliases=["use"], help="切换 chat 默认激活档位")
    p_env_act.add_argument("name", nargs="?", default=None, help="目标档位名称")
    p_env_act.add_argument("-n", "--env-name", default=None, help="目标档位名称（可选 -n 写法）")
    p_env_act.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_env_rm = env_sub.add_parser("remove", aliases=["rm", "delete"], help="删除指定存档环境")
    p_env_rm.add_argument("name", nargs="?", default=None, help="要删除的档位名称")
    p_env_rm.add_argument("-n", "--env-name", default=None, help="要删除的档位名称（可选 -n 写法）")
    p_env_rm.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_env_reset = env_sub.add_parser("reset", aliases=["clear"], help="清空指定档位的记忆与会话")
    p_env_reset.add_argument("name", nargs="?", default=None, help="要清空的档位名称")
    p_env_reset.add_argument("-n", "--env-name", default=None, help="要清空的档位名称（可选 -n 写法）")
    p_env_reset.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_env_info = env_sub.add_parser("info", help="查看档位详情")
    p_env_info.add_argument("name", nargs="?", default=None, help="档位名称（默认当前激活档位）")
    p_env_info.add_argument("-n", "--env-name", default=None, help="档位名称（可选 -n 写法）")
    p_env_info.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_env_persona = env_sub.add_parser("persona", help="查看或设置指定档位的人格提示词 (persona.md)")
    p_env_persona.add_argument("name", nargs="?", default=None, help="档位名称（默认当前激活档位）")
    p_env_persona.add_argument("-n", "--env-name", default=None, help="档位名称（可选 -n 写法）")
    p_env_persona.add_argument("--set", dest="set_text", default=None, help="直接写入一段人格提示词文本")
    p_env_persona.add_argument("--file", dest="file_path", default=None, help="从指定文本/Markdown 文件导入人格提示词")
    p_env_persona.add_argument("--clear", action="store_true", help="清空该档位的人格提示词")
    p_env_persona.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    p_envs = sub.add_parser("envs", help="env list 的快捷别名")
    p_envs.add_argument("--data-root", default="data", help="多档存储根目录（默认 data）")

    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(["lab"])
    if args.command == "envs":
        args.env_action = "list"
        return _handle_env_command(args)
    if args.command == "env":
        if not args.env_action:
            args.env_action = "list"
            args.data_root = getattr(args, "data_root", "data")
        return _handle_env_command(args)
    if args.command == "lab":
        try:
            return asyncio.run(_run_lab(args))
        except FileNotFoundError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 0
    if args.command == "chat":
        cfg = LabConfig.load(args.env)
        try:
            if args.data_dir:
                return run_desktop_chat(
                    cfg,
                    backend=args.backend,
                    memory=args.memory,
                    data_dir=args.data_dir,
                    host=args.host,
                    enable_lab=not args.no_lab,
                    lab_port=args.lab_port,
                    random_env=args.random_env,
                )
            pm = ProfileManager(args.data_root)
            info = pm.resolve_for_chat(args.env_name)
            return run_desktop_chat(
                cfg,
                backend=args.backend,
                memory=args.memory,
                data_dir=info.path,
                host=args.host,
                enable_lab=not args.no_lab,
                lab_port=args.lab_port,
                random_env=args.random_env,
                profile_manager=pm,
                profile_name=info.name,
                shared_gmail_dir=pm.shared_gmail_dir,
                seed_default_drive=False,
            )
        except (ValueError, FileNotFoundError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
