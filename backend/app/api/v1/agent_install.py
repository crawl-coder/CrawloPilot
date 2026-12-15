"""
Agent v1 一行安装（无 SSH 场景，计划 6.4）的公开下载端点。

- ``GET /agent-install/install.sh``：安装脚本（不含令牌；令牌由管理员在
  ``POST /servers/{id}/agent/install-command`` 拿到的命令里经环境变量传入）；
- ``GET /agent-install/crawlo_agent_v1.py``：Agent v1 客户端文件，响应头带 ``X-Release-Sha256`` /
  ``X-Release-Version``，安装脚本按渲染时嵌入的 SHA-256 校验。

两者都不需要登录（被安装的机器还没有任何凭据），内容与仓库里的开源文件一致，不含任何秘密。
"""
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse

from app.services import agent_deploy_service as deploy
from app.core.permissions import requires, PUBLIC

router = APIRouter(prefix="/agent-install", tags=["Agent 安装"])


@router.get("/install.sh", response_class=PlainTextResponse)
@requires(PUBLIC)
async def install_script():
    if deploy.agent_script_info() is None:
        raise HTTPException(status_code=404, detail="控制面还没有 Agent v1 客户端文件（agent/crawlo_agent_v1.py）")
    return PlainTextResponse(deploy.render_install_script(), media_type="text/x-shellscript")


@router.get("/crawlo_agent_v1.py")
@requires(PUBLIC)
async def agent_file():
    info = deploy.agent_script_info()
    if info is None:
        raise HTTPException(status_code=404, detail="控制面还没有 Agent v1 客户端文件（agent/crawlo_agent_v1.py）")
    return FileResponse(info["path"], media_type="text/x-python", headers={
        "X-Release-Sha256": info["sha256"],
        "X-Release-Version": info["version"] or "",
        "ETag": f'"{info["sha256"]}"',
    })
