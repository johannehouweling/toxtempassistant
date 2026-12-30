# Build from the repository root. No Django, project credentials or network at runtime.
FROM python:3.12-slim AS render
WORKDIR /build
COPY myocyte/error_pages/ error_pages/
RUN python -m error_pages /pages/toxtempassistant

FROM nginx:mainline-alpine
COPY myocyte/error_pages/default.conf /etc/nginx/conf.d/default.conf
COPY --from=render /pages/ /srv/errors/
