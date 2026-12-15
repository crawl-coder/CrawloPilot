"""
准备本机 Agent（V3 P2）：确保库里有一台本机服务器（server.is_local），未注册时生成注册令牌写到文件。

用法（在 backend/ 目录下，需要能连数据库，迁移已完成）：
    python scripts/setup_local_agent.py --token-file /var/lib/crawlo-agent/enroll_token
    python scripts/setup_local_agent.py --token-file <路径> --name local --ttl 604800
    python scripts/setup_local_agent.py --token-file <路径> --reenroll   # Agent 状态目录丢失后重新注册

幂等：
- 本机服务器已存在就沿用（只会有一台）；
- 已注册（库里有节点令牌）时不写文件，以 0 退出——Agent 用状态目录里的节点令牌；
- 文件里已有仍然有效、未被使用的注册令牌时沿用，不重新签发。
compose 的 setup-local-agent 一次性服务（profile local-agent）与 start-dev.sh --with-local-agent 调用本脚本。
输出不包含令牌明文。
"""
import argparse
import os
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


def main(argv=None) -> int:
    from app.core.config import settings
    from app.services.local_agent import DEFAULT_ENROLL_TTL_SECONDS

    parser = argparse.ArgumentParser(description="确保存在本机服务器并按需生成注册令牌")
    parser.add_argument("--token-file", required=True, help="注册令牌写入的文件（权限 0600）")
    parser.add_argument("--name", default=settings.LOCAL_AGENT_SERVER_NAME, help="新建时的服务器名称")
    parser.add_argument("--host", default="localhost", help="新建时记录的主机地址（仅展示）")
    parser.add_argument("--ttl", type=int, default=DEFAULT_ENROLL_TTL_SECONDS, help="注册令牌有效期（秒）")
    parser.add_argument("--reenroll", action="store_true",
                        help="吊销现有令牌并重新签发注册令牌（Agent 状态目录丢失时用；之后旧 Agent 的令牌失效）")
    args = parser.parse_args(argv)

    from app.core.database import SessionLocal
    from app.services.local_agent import LocalAgentError, ensure_local_server, prepare_enroll_token

    db = SessionLocal()
    try:
        try:
            server, created = ensure_local_server(db, args.name, args.host)
        except LocalAgentError as e:
            print(f"错误：{e}", file=sys.stderr)
            return 1
        action = prepare_enroll_token(db, server, args.token_file, reenroll=args.reenroll, ttl_seconds=args.ttl)
    finally:
        db.close()
    print(f"本机服务器：{server.name}（id={server.id}）{'已创建' if created else '已存在'}")
    print({
        "enrolled": "已注册：未生成注册令牌（Agent 使用状态目录里的节点令牌；状态目录丢失时加 --reenroll）",
        "reused": f"沿用 {args.token_file} 中仍然有效的注册令牌",
        "issued": f"注册令牌已写入 {args.token_file}",
    }[action])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
