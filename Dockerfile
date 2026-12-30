# 客服智能体镜像。构建：scripts/build_image.sh（从某个 Git 提交构建，保证“镜像里是什么”说得清）
# 启动：docker compose up -d，见 compose.yaml
FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# 先装依赖、后拷代码：只改代码时，这一层直接用缓存
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

# 逐项拷贝，不写 COPY . .：测试、文档、评测集不进镜像，以后多出来的文件也不会被顺手带进去。
# 名字里的 [ ] 表示“有就拷”：1.0.x 没有这两个目录和脚本，也要能用这份 Dockerfile 构建
COPY app ./app
COPY data ./data
COPY confi[g] ./config/
COPY scripts/rollou[t].py scripts/purge_dat[a].py ./scripts/

# 用普通用户运行。就算程序被攻破，也改不了镜像里的代码
RUN useradd --uid 10001 --no-create-home app && install -d -o 10001 -g 10001 /data
USER 10001
VOLUME /data

ARG GIT_SHA=unknown
ARG VERSION=dev
ENV GIT_SHA=$GIT_SHA APP_DB_PATH=/data/app.db INDEX_DIR=/data/index
LABEL org.opencontainers.image.source="https://github.com/kkzho/temu_cs_agent_repo" \
      org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.revision=$GIT_SHA

EXPOSE 8000
# 用 /healthz 而不是 /readyz：1.0.x 没有后者，退回旧版本时健康检查也要能用
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

# 只能开一个进程：会话存在内存里，多开几个进程，同一个用户会被分到不同进程，会话就丢了。
# 停止时最多等 30 秒，让正在处理的对话跑完再退出
CMD ["uvicorn", "app.gateway.api:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "30"]
