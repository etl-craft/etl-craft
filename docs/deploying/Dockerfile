ARG BASE_IMAGE
FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv
FROM ${BASE_IMAGE}
ARG ETL_CRAFT_REQUIREMENT
USER root
RUN --mount=type=bind,from=uv,source=/uv,target=/tmp/uv --mount=type=bind,source=wheels,target=/tmp/wheels \
    if [ -n "$ETL_CRAFT_REQUIREMENT" ]; then \
      base=$(etl-craft --version) && \
      /tmp/uv pip install --python /opt/etl-craft/bin/python --no-cache --compile-bytecode --link-mode=copy \
        --find-links /tmp/wheels "$ETL_CRAFT_REQUIREMENT" && \
      installed=$(etl-craft --version) && \
      if [ "$installed" != "$base" ]; then \
        echo "BASE_IMAGE has $base, but ETL_CRAFT_REQUIREMENT ($ETL_CRAFT_REQUIREMENT) installs $installed." \
          "Use the same version in both." >&2; \
        exit 1; \
      fi; \
    fi
USER 10001:10001
COPY --chown=10001:10001 project/ /project/
