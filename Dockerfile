# reMarkable Pencil Bridge
FROM python:3.13-slim AS rmapi
ARG TARGETARCH
# rmapi is a separate AGPL-3.0 project. It is downloaded from its own releases and checked.
RUN python - <<'EOF'
import hashlib, io, os, platform, tarfile, urllib.request
sums = {"amd64": "117616151d11937446ead6972b0934f97155443087f8406141db38fd1ac8fb25",
        "arm64": "645c170d8119b4dcb652cf79612e362fcb032dc0e5869ff520eec1324da39637"}
arch = os.environ.get("TARGETARCH") or {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
url = f"https://github.com/ddvk/rmapi/releases/download/v0.0.35/rmapi-linux-{arch}.tar.gz"
data = urllib.request.urlopen(url, timeout=120).read()
assert hashlib.sha256(data).hexdigest() == sums[arch], "rmapi checksum does not match"
with tarfile.open(fileobj=io.BytesIO(data)) as t, open("/rmapi", "wb") as f:
    f.write(t.extractfile("rmapi").read())
os.chmod("/rmapi", 0o755)
EOF

FROM python:3.13-slim
RUN pip install --no-cache-dir rmscene==0.8.0
COPY --from=rmapi /rmapi /usr/local/bin/rmapi
COPY bridge.py page.html /app/
WORKDIR /app
# Everything private (login token, PIN, backups) lives in /data, never in the image.
RUN mkdir -p /data/tmp /data/.config /data/.cache && chown -R 1000:1000 /data && chmod 700 /data
ENV HOME=/data BRIDGE_DATA=/data TMPDIR=/data/tmp PYTHONDONTWRITEBYTECODE=1
VOLUME /data
USER 1000:1000
EXPOSE 8095
CMD ["python", "bridge.py", "--host", "0.0.0.0", "--port", "8095"]
