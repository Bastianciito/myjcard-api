FROM astral/uv:0.11.19@sha256:b46b03ddfcfbf8f547af7e9eaefdf8a39c8cebcba7c98858d3162bd28cf536f6 AS uv

FROM python:3.13.17-slim-trixie@sha256:d98cc29d3266e535dd9da1099688d9cb3ca4753813571e071763d17725460962 AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app/ app/
RUN uv sync --frozen --no-dev \
 && /app/.venv/bin/python -m compileall -q app \
 && rm -f /app/.venv/.lock

FROM python:3.13.17-slim-trixie@sha256:d98cc29d3266e535dd9da1099688d9cb3ca4753813571e071763d17725460962 AS runtime
RUN apt-get update \
 && apt-get install --yes --no-install-recommends ffmpeg \
    apt=3.0.4 \
    libapt-pkg7.0=3.0.4 \
    libc-bin=2.41-12+deb13u6 \
    libc6=2.41-12+deb13u6 \
    libssl3t64=3.5.10-1~deb13u1 \
    libzstd1=1.5.7+dfsg-1+deb13u1 \
    login.defs=1:4.17.5-0+deb13u1 \
    openssl=3.5.10-1~deb13u1 \
    openssl-provider-legacy=3.5.10-1~deb13u1 \
    passwd=1:4.17.5-0+deb13u1 \
    zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 myjcard \
 && useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent --no-create-home \
    --shell /usr/sbin/nologin myjcard \
 && rm -rf /usr/local/bin/pip* \
    /usr/local/lib/python3.13/ensurepip \
    /usr/local/lib/python3.13/site-packages/pip* \
    /usr/bin/apt /usr/bin/apt-* /usr/bin/debconf-apt-progress /usr/lib/apt /usr/lib/*-linux-gnu/libapt-* \
    /usr/bin/dpkg /usr/bin/dpkg-* /usr/sbin/dpkg-* /usr/lib/dpkg /usr/libexec/dpkg /usr/share/dpkg \
    /usr/bin/update-alternatives /usr/sbin/start-stop-daemon \
    /usr/bin/su /usr/sbin/runuser /etc/pam.d/su /etc/pam.d/su-l /etc/pam.d/runuser /etc/pam.d/runuser-l \
    /usr/share/bash-completion /etc/cron.daily/apt-compat /etc/cron.daily/dpkg /etc/logrotate.d/apt /etc/logrotate.d/dpkg \
    /usr/lib/systemd/system/apt-daily* /usr/lib/systemd/system/dpkg-db-backup* \
    /etc/systemd/system/timers.target.wants /var/lib/systemd/deb-systemd-helper-enabled \
 && find / -xdev -perm /6000 -exec chmod ug-s {} +
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app
COPY alembic.ini ./
COPY migrations/ migrations/
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "5"]
