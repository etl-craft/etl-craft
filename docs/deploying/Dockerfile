ARG BASE_IMAGE
FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv
FROM ${BASE_IMAGE} AS dependencies
USER root
ARG ETL_CRAFT_REQUIREMENT
COPY --from=uv /uv /tmp/uv
COPY wheels/ /tmp/wheels/
RUN if [ -n "$ETL_CRAFT_REQUIREMENT" ]; then \
      /tmp/uv pip install --python /opt/etl-craft/bin/python --no-cache --compile-bytecode --link-mode=copy \
        --find-links /tmp/wheels "$ETL_CRAFT_REQUIREMENT"; \
    fi
FROM ${BASE_IMAGE}
COPY --from=dependencies /opt/etl-craft /opt/etl-craft
COPY --chown=10001:10001 project/ /project/
