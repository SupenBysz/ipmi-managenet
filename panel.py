#!/usr/bin/env python3
import base64
import html
import json
import os
import re
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse
from urllib.request import Request, urlopen


NAMESPACE = os.environ.get("POD_NAMESPACE") or open(
    "/var/run/secrets/kubernetes.io/serviceaccount/namespace", "r", encoding="utf-8"
).read().strip()
API_SERVER = "https://kubernetes.default.svc"
TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"

PANEL_USERNAME = os.environ.get("PANEL_USERNAME", "")
PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "")
TARGET_SECRET = os.environ.get("TARGET_SECRET", "ikvm-targets")
RUNTIME_CONFIG = os.environ.get("RUNTIME_CONFIG", "supermicro-java-ikvm-config")
SESSION_DOMAIN = os.environ.get("SESSION_DOMAIN", "impi.jditco.ltd")
SESSION_HOST_TEMPLATE = os.environ.get("SESSION_HOST_TEMPLATE", "{id}." + SESSION_DOMAIN)
SESSION_IMAGE = os.environ.get("SESSION_IMAGE", "ghcr.io/mistercalvin/supermicro-java-ikvm:latest")
SESSION_NODE = os.environ.get("SESSION_NODE", "k3s-worker-01")
INGRESS_CLASS = os.environ.get("INGRESS_CLASS", "traefik")
SESSION_AUTH_MIDDLEWARE = os.environ.get(
    "SESSION_AUTH_MIDDLEWARE",
    "ops-supermicro-ikvm-ikvm-session-basic-auth@kubernetescrd",
)
DEFAULT_WIDTH = os.environ.get("DEFAULT_WIDTH", "1280")
DEFAULT_HEIGHT = os.environ.get("DEFAULT_HEIGHT", "800")
IMAGE_LIBRARY_HOST_PATH = os.environ.get("IMAGE_LIBRARY_HOST_PATH", "/srv/k3s-data/ikvm/images")
IMAGE_LIBRARY_PANEL_PATH = os.environ.get("IMAGE_LIBRARY_PANEL_PATH", "/image-library")
DOWNLOADER_IMAGE = os.environ.get("DOWNLOADER_IMAGE", "docker.io/library/python:3.12-alpine")
DOWNLOAD_HISTORY_LIMIT = int(os.environ.get("DOWNLOAD_HISTORY_LIMIT", "8"))
DOWNLOAD_MAX_THREADS = int(os.environ.get("DOWNLOAD_MAX_THREADS", "8"))

ID_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,38}[a-z0-9])?$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,139}$")
DISPLAY_OPTIONS = [
    ("1024x768", "1024 x 768"),
    ("1280x800", "1280 x 800"),
    ("1366x768", "1366 x 768"),
    ("1600x900", "1600 x 900"),
    ("1920x1080", "1920 x 1080"),
]
STATE_TEXT = {
    "not-created": "未启动",
    "stopped": "已停止",
    "starting": "启动中",
    "ready": "已就绪",
}
POD_PHASE_TEXT = {
    "Pending": "等待中",
    "Running": "下载中",
    "Succeeded": "已完成",
    "Failed": "失败",
    "Completed": "已完成",
    "Error": "失败",
    "Unknown": "未知",
    "deleted": "已清理",
}

DOWNLOAD_SCRIPT = r'''
import os
import sys
import time
import threading
import urllib.request
from urllib.error import HTTPError

url = os.environ["DOWNLOAD_URL"]
name = os.environ["OUTPUT_NAME"]
threads = max(1, min(16, int(os.environ.get("THREADS", "4") or "4")))
dest = os.path.join("/images", name)
tmp = dest + ".download"
ua = "ikvm-image-downloader/20260723"

def req(method="GET", headers=None):
    h = {"User-Agent": ua}
    if headers:
        h.update(headers)
    return urllib.request.Request(url, method=method, headers=h)

def size_of(path):
    try:
        return os.path.getsize(path)
    except FileNotFoundError:
        return 0

def probe():
    try:
        with urllib.request.urlopen(req("HEAD"), timeout=20) as resp:
            length = int(resp.headers.get("Content-Length") or 0)
            ranges = "bytes" in (resp.headers.get("Accept-Ranges") or "").lower()
            return length, ranges
    except Exception:
        with urllib.request.urlopen(req("GET", {"Range": "bytes=0-0"}), timeout=20) as resp:
            content_range = resp.headers.get("Content-Range") or ""
            if "/" in content_range:
                try:
                    return int(content_range.rsplit("/", 1)[1]), True
                except ValueError:
                    pass
            return int(resp.headers.get("Content-Length") or 0), False

def reporter(stop, progress, total, started):
    last_bytes = 0
    last_time = started
    while not stop.wait(1):
        now = time.time()
        done = sum(progress)
        speed = (done - last_bytes) / max(0.001, now - last_time)
        last_bytes = done
        last_time = now
        if total:
            print(f"progress bytes={done}/{total} pct={done*100/total:.2f} speed={speed/1048576:.2f}MiB/s", flush=True)
        else:
            print(f"progress bytes={done} speed={speed/1048576:.2f}MiB/s", flush=True)

def download_single(total):
    existing = size_of(tmp)
    headers = {}
    mode = "wb"
    if existing and total and existing < total:
        headers["Range"] = f"bytes={existing}-"
        mode = "ab"
    elif existing and (not total or existing >= total):
        os.replace(tmp, dest)
        os.chmod(dest, 0o644)
        print(f"complete file={name} bytes={size_of(dest)} existing=true", flush=True)
        return
    done = existing
    started = last = time.time()
    with urllib.request.urlopen(req("GET", headers), timeout=60) as resp, open(tmp, mode) as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            now = time.time()
            if now - last >= 1:
                speed = done / max(0.001, now - started)
                if total:
                    print(f"progress bytes={done}/{total} pct={done*100/total:.2f} speed={speed/1048576:.2f}MiB/s", flush=True)
                else:
                    print(f"progress bytes={done} speed={speed/1048576:.2f}MiB/s", flush=True)
                last = now
    os.replace(tmp, dest)
    os.chmod(dest, 0o644)
    print(f"complete file={name} bytes={size_of(dest)}", flush=True)

def download_range(total):
    chunk = total // threads
    ranges = []
    start = 0
    for idx in range(threads):
        end = total - 1 if idx == threads - 1 else start + chunk - 1
        ranges.append((idx, start, end))
        start = end + 1
    progress = [0] * len(ranges)
    errors = []
    stop = threading.Event()
    started = time.time()
    rep = threading.Thread(target=reporter, args=(stop, progress, total, started), daemon=True)
    rep.start()

    def worker(idx, start, end):
        part = f"{tmp}.part{idx}"
        existing = size_of(part)
        expected = end - start + 1
        if existing >= expected:
            progress[idx] = expected
            return
        progress[idx] = existing
        headers = {"Range": f"bytes={start + existing}-{end}"}
        try:
            with urllib.request.urlopen(req("GET", headers), timeout=60) as resp, open(part, "ab") as fh:
                while True:
                    data = resp.read(1024 * 1024)
                    if not data:
                        break
                    fh.write(data)
                    progress[idx] += len(data)
        except HTTPError as exc:
            if exc.code == 416 and size_of(part) >= expected:
                progress[idx] = expected
                return
            errors.append(f"part {idx}: HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"part {idx}: {type(exc).__name__}: {exc}")

    workers = []
    for item in ranges:
        t = threading.Thread(target=worker, args=item, daemon=False)
        workers.append(t)
        t.start()
    for t in workers:
        t.join()
    stop.set()
    rep.join(timeout=1)
    if errors:
        raise RuntimeError("; ".join(errors))
    with open(tmp, "wb") as out:
        for idx, start, end in ranges:
            part = f"{tmp}.part{idx}"
            with open(part, "rb") as fh:
                while True:
                    data = fh.read(1024 * 1024)
                    if not data:
                        break
                    out.write(data)
            os.remove(part)
    if size_of(tmp) != total:
        raise RuntimeError(f"downloaded size mismatch: {size_of(tmp)} != {total}")
    os.replace(tmp, dest)
    os.chmod(dest, 0o644)
    elapsed = max(0.001, time.time() - started)
    print(f"complete file={name} bytes={total} avg={total/elapsed/1048576:.2f}MiB/s", flush=True)

if os.path.exists(dest):
    print(f"complete file={name} bytes={size_of(dest)} existing=true", flush=True)
    sys.exit(0)

total, range_ok = probe()
print(f"start file={name} threads={threads} bytes={total or 'unknown'} range={range_ok}", flush=True)
if total and range_ok and threads > 1:
    download_range(total)
else:
    download_single(total)
'''


def die(msg):
    print(msg, file=sys.stderr, flush=True)
    sys.exit(1)


if not PANEL_USERNAME or not PANEL_PASSWORD:
    die("PANEL_USERNAME/PANEL_PASSWORD are required")


with open(TOKEN_PATH, "r", encoding="utf-8") as f:
    TOKEN = f.read().strip()

SSL_CTX = ssl.create_default_context(cafile=CA_PATH)


class K8sError(Exception):
    def __init__(self, status, body):
        super().__init__(f"Kubernetes API {status}: {body}")
        self.status = status
        self.body = body


def b64(value):
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def unb64(value):
    return base64.b64decode(value.encode("ascii")).decode("utf-8")


def slugify_target_id(raw_id, name, host):
    seed = (raw_id or name or host or "").strip().lower()
    if seed.count(".") >= 1 and not raw_id:
        seed = "ip-" + seed
    slug = re.sub(r"[^a-z0-9]+", "-", seed).strip("-")
    if not slug:
        slug = f"target-{int(time.time())}"
    if slug[0].isdigit():
        slug = "bmc-" + slug
    slug = slug[:40].strip("-")
    return slug or f"target-{int(time.time())}"


def split_display(value):
    display = (value or f"{DEFAULT_WIDTH}x{DEFAULT_HEIGHT}").strip().lower()
    if "x" not in display:
        return DEFAULT_WIDTH, DEFAULT_HEIGHT
    left, right = display.split("x", 1)
    if left.isdigit() and right.isdigit():
        return left, right
    return DEFAULT_WIDTH, DEFAULT_HEIGHT


def display_select_options(current=None):
    selected = current or f"{DEFAULT_WIDTH}x{DEFAULT_HEIGHT}"
    rows = []
    for value, label in DISPLAY_OPTIONS:
        attr = " selected" if value == selected else ""
        rows.append(f"<option value='{html.escape(value)}'{attr}>{html.escape(label)}</option>")
    if selected not in [value for value, _ in DISPLAY_OPTIONS]:
        rows.append(f"<option value='{html.escape(selected)}' selected>{html.escape(selected)}</option>")
    return "".join(rows)


def k8s(method, path, payload=None, content_type="application/json"):
    data = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = content_type
    request = Request(API_SERVER + path, data=data, method=method, headers=headers)
    try:
        with urlopen(request, timeout=20, context=SSL_CTX) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise K8sError(exc.code, body) from exc


def k8s_get(path, default=None):
    try:
        return k8s("GET", path)
    except K8sError as exc:
        if exc.status == 404:
            return default
        raise


def k8s_text(path):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    request = Request(API_SERVER + path, method="GET", headers=headers)
    try:
        with urlopen(request, timeout=20, context=SSL_CTX) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise K8sError(exc.code, body) from exc


def k8s_delete(path):
    try:
        return k8s("DELETE", path, {})
    except K8sError as exc:
        if exc.status == 404:
            return {}
        raise


def upsert(path, create_path, obj):
    existing = k8s_get(path)
    if existing is None:
        return k8s("POST", create_path, obj)
    return k8s("PATCH", path, obj, "application/merge-patch+json")


def targets_secret_path():
    return f"/api/v1/namespaces/{NAMESPACE}/secrets/{TARGET_SECRET}"


def load_targets():
    secret = k8s_get(targets_secret_path())
    if secret is None:
        secret = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": TARGET_SECRET, "namespace": NAMESPACE},
            "type": "Opaque",
            "data": {"targets.json": b64("[]")},
        }
        k8s("POST", f"/api/v1/namespaces/{NAMESPACE}/secrets", secret)
    raw = (secret.get("data") or {}).get("targets.json")
    if not raw:
        return []
    return json.loads(unb64(raw))


def save_targets(targets):
    body = {"data": {"targets.json": b64(json.dumps(targets, separators=(",", ":")))}}
    k8s("PATCH", targets_secret_path(), body, "application/merge-patch+json")


def target_by_id(targets, target_id):
    for item in targets:
        if item.get("id") == target_id:
            return item
    return None


def resource_base(target_id):
    return f"ikvm-session-{target_id}"


def session_host(target_id):
    return SESSION_HOST_TEMPLATE.replace("{id}", target_id)


def secret_name(target_id):
    return f"ikvm-target-{target_id}"


def download_pod_name(target_id):
    short_id = target_id[:28].strip("-") or "target"
    return f"ikvm-dl-{short_id}-{int(time.time())}"


def labels(target_id):
    return {
        "app.kubernetes.io/name": "supermicro-java-ikvm-session",
        "app.kubernetes.io/part-of": "ops-supermicro-ikvm",
        "ikvm.kysion.io/target-id": target_id,
    }


def download_labels(target_id):
    data = labels(target_id)
    data.update(
        {
            "app.kubernetes.io/name": "ikvm-image-download",
            "ikvm.kysion.io/download": "image-library",
        }
    )
    return data


def sanitize_media_filename(raw_name, url):
    name = (raw_name or "").strip()
    if not name:
        path = unquote(urlparse(url).path or "")
        name = os.path.basename(path.rstrip("/")) or f"image-{int(time.time())}.iso"
    name = re.sub(r"[^A-Za-z0-9._+-]+", "-", name).strip(".-")
    if not name:
        name = f"image-{int(time.time())}.iso"
    name = name[:140].strip(".-")
    if not FILE_RE.match(name):
        raise ValueError("文件名无效：只能使用字母、数字、点、下划线、加号和连字符，长度不超过 140。")
    return name


def sanitize_media_choice(value):
    name = (value or "").strip()
    if not name:
        return ""
    if not FILE_RE.match(name):
        raise ValueError("镜像文件名无效。")
    return name


def parse_download_threads(value):
    try:
        threads = int(value or "4")
    except ValueError:
        threads = 4
    return max(1, min(DOWNLOAD_MAX_THREADS, threads))


def list_images():
    rows = []
    try:
        names = os.listdir(IMAGE_LIBRARY_PANEL_PATH)
    except FileNotFoundError:
        return rows
    for name in sorted(names):
        if name.startswith(".") or name.endswith(".download") or ".download.part" in name:
            continue
        if not FILE_RE.match(name):
            continue
        path = os.path.join(IMAGE_LIBRARY_PANEL_PATH, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not os.path.isfile(path):
            continue
        rows.append({"name": name, "size": st.st_size, "mtime": int(st.st_mtime)})
    return rows


def image_select_options(current=""):
    rows = ["<option value=''>不预选，手动选择</option>"]
    for item in list_images():
        name = item["name"]
        attr = " selected" if name == current else ""
        rows.append(f"<option value='{html.escape(name)}'{attr}>{html.escape(name)} ({human_size(item['size'])})</option>")
    if current and current not in [item["name"] for item in list_images()]:
        rows.append(f"<option value='{html.escape(current)}' selected>{html.escape(current)}（文件当前不存在）</option>")
    return "".join(rows)


def human_size(value):
    try:
        size = float(value)
    except Exception:
        return ""
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f}{unit}" if unit != "B" else f"{int(size)}B"
        size /= 1024


def ensure_target_secret(target):
    name = secret_name(target["id"])
    obj = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels(target["id"])},
        "type": "Opaque",
        "data": {
            "KVM_HOST": b64(target["host"]),
            "KVM_USER": b64(target["user"]),
            "KVM_PASS": b64(target["pass"]),
        },
    }
    path = f"/api/v1/namespaces/{NAMESPACE}/secrets/{name}"
    upsert(path, f"/api/v1/namespaces/{NAMESPACE}/secrets", obj)


def pvc_obj(name, target_id, size):
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels(target_id)},
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": "local-path",
            "resources": {"requests": {"storage": size}},
        },
    }


def ensure_pvc(name, target_id, size):
    path = f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/{name}"
    if k8s_get(path) is None:
        k8s("POST", f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims", pvc_obj(name, target_id, size))


def ensure_vmedia_pvc(target_id):
    ensure_pvc(f"{resource_base(target_id)}-vmedia", target_id, "20Gi")


def start_media_download(target, url, filename, threads):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("镜像下载地址必须是 http 或 https URL。")
    target_id = target["id"]
    name = sanitize_media_filename(filename, url)
    pod_name = download_pod_name(target_id)
    selector = download_labels(target_id)
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": pod_name, "namespace": NAMESPACE, "labels": selector},
        "spec": {
            "restartPolicy": "Never",
            "nodeSelector": {"kubernetes.io/hostname": SESSION_NODE},
            "containers": [
                {
                    "name": "downloader",
                    "image": DOWNLOADER_IMAGE,
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["python3", "-c", DOWNLOAD_SCRIPT],
                    "env": [
                        {"name": "DOWNLOAD_URL", "value": url},
                        {"name": "OUTPUT_NAME", "value": name},
                        {"name": "THREADS", "value": str(threads)},
                    ],
                    "resources": {
                        "requests": {"cpu": "100m", "memory": "128Mi"},
                        "limits": {"cpu": "2", "memory": "512Mi"},
                    },
                    "volumeMounts": [{"name": "image-library", "mountPath": "/images"}],
                }
            ],
            "volumes": [
                {
                    "name": "image-library",
                    "hostPath": {"path": IMAGE_LIBRARY_HOST_PATH, "type": "DirectoryOrCreate"},
                }
            ],
        },
    }
    k8s("POST", f"/api/v1/namespaces/{NAMESPACE}/pods", pod)
    entry = {
        "pod": pod_name,
        "file": name,
        "threads": threads,
        "created_at": int(time.time()),
    }
    targets = load_targets()
    updated = False
    for item in targets:
        if item.get("id") == target_id:
            downloads = [d for d in item.get("downloads", []) if d.get("pod") != pod_name]
            downloads.insert(0, entry)
            item["downloads"] = downloads[:DOWNLOAD_HISTORY_LIMIT]
            updated = True
            break
    if updated:
        save_targets(targets)
    return entry


def pod_phase(pod_name):
    pod = k8s_get(f"/api/v1/namespaces/{NAMESPACE}/pods/{pod_name}")
    if pod is None:
        return "deleted"
    status = pod.get("status") or {}
    phase = status.get("phase") or "Unknown"
    statuses = status.get("containerStatuses") or []
    if statuses:
        state = statuses[0].get("state") or {}
        waiting = state.get("waiting")
        terminated = state.get("terminated")
        if waiting and waiting.get("reason"):
            return waiting["reason"]
        if terminated and terminated.get("reason"):
            return terminated["reason"]
    return phase


def pod_log_tail(pod_name):
    try:
        return k8s_text(
            f"/api/v1/namespaces/{NAMESPACE}/pods/{pod_name}/log?"
            + urlencode({"container": "downloader", "tailLines": "30"})
        )[-4000:]
    except K8sError as exc:
        if exc.status in (400, 404):
            return ""
        raise


def delete_download(target_id, pod_name):
    k8s_delete(f"/api/v1/namespaces/{NAMESPACE}/pods/{pod_name}")
    targets = load_targets()
    for item in targets:
        if item.get("id") == target_id:
            item["downloads"] = [d for d in item.get("downloads", []) if d.get("pod") != pod_name]
            break
    save_targets(targets)


def ensure_session(target):
    target_id = target["id"]
    base = resource_base(target_id)
    selected_media = sanitize_media_choice(target.get("media_image") or "")
    ensure_target_secret(target)
    ensure_pvc(f"{base}-config", target_id, "1Gi")
    ensure_pvc(f"{base}-vmedia", target_id, "20Gi")
    ensure_pvc(f"{base}-screenshots", target_id, "5Gi")

    selector = labels(target_id)
    dep = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": base, "namespace": NAMESPACE, "labels": selector},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": selector},
            "strategy": {"type": "Recreate"},
            "template": {
                "metadata": {"labels": selector},
                "spec": {
                    "nodeSelector": {"kubernetes.io/hostname": SESSION_NODE},
                    "initContainers": [
                        {
                            "name": "media-link",
                            "image": DOWNLOADER_IMAGE,
                            "imagePullPolicy": "IfNotPresent",
                            "command": [
                                "/bin/sh",
                                "-ec",
                                (
                                    "rm -f /vmedia/selected-cdrom /vmedia/selected-cdrom.*; "
                                    "if [ -n \"$SELECTED_MEDIA\" ]; then "
                                    "if [ ! -f \"/vmedia/images/$SELECTED_MEDIA\" ]; then "
                                    "echo \"selected media not found: $SELECTED_MEDIA\"; exit 0; fi; "
                                    "ext=\"${SELECTED_MEDIA##*.}\"; "
                                    "case \"$ext\" in iso|ISO) link=selected-cdrom.iso ;; img|IMG) link=selected-cdrom.img ;; *) link=selected-cdrom ;; esac; "
                                    "cp \"/vmedia/images/$SELECTED_MEDIA\" \"/vmedia/$link.tmp\"; "
                                    "chown app:app \"/vmedia/$link.tmp\" 2>/dev/null || true; "
                                    "chmod 0644 \"/vmedia/$link.tmp\"; "
                                    "mv -f \"/vmedia/$link.tmp\" \"/vmedia/$link\"; "
                                    "echo \"selected media copied: $link <- images/$SELECTED_MEDIA\"; "
                                    "fi"
                                ),
                            ],
                            "env": [{"name": "SELECTED_MEDIA", "value": selected_media}],
                            "volumeMounts": [
                                {"name": "vmedia", "mountPath": "/vmedia"},
                                {"name": "image-library", "mountPath": "/vmedia/images", "readOnly": True},
                            ],
                        }
                    ],
                    "containers": [
                        {
                            "name": "supermicro-java-ikvm",
                            "image": SESSION_IMAGE,
                            "imagePullPolicy": "IfNotPresent",
                            "envFrom": [{"configMapRef": {"name": RUNTIME_CONFIG}}],
                            "env": [
                                {"name": "KVM_HOST", "valueFrom": {"secretKeyRef": {"name": secret_name(target_id), "key": "KVM_HOST"}}},
                                {"name": "KVM_USER", "valueFrom": {"secretKeyRef": {"name": secret_name(target_id), "key": "KVM_USER"}}},
                                {"name": "KVM_PASS", "valueFrom": {"secretKeyRef": {"name": secret_name(target_id), "key": "KVM_PASS"}}},
                                {"name": "DISPLAY_WIDTH", "value": str(target.get("width") or DEFAULT_WIDTH)},
                                {"name": "DISPLAY_HEIGHT", "value": str(target.get("height") or DEFAULT_HEIGHT)},
                                {"name": "IKVM_SELECTED_MEDIA", "value": selected_media},
                            ],
                            "ports": [
                                {"name": "web", "containerPort": 5800, "protocol": "TCP"},
                                {"name": "vnc", "containerPort": 5900, "protocol": "TCP"},
                            ],
                            "readinessProbe": {
                                "tcpSocket": {"port": "web"},
                                "initialDelaySeconds": 20,
                                "periodSeconds": 10,
                                "timeoutSeconds": 3,
                                "failureThreshold": 6,
                            },
                            "livenessProbe": {
                                "tcpSocket": {"port": "web"},
                                "initialDelaySeconds": 60,
                                "periodSeconds": 20,
                                "timeoutSeconds": 3,
                                "failureThreshold": 6,
                            },
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "256Mi"},
                                "limits": {"cpu": "2", "memory": "2Gi"},
                            },
                            "volumeMounts": [
                                {"name": "config", "mountPath": "/config"},
                                {"name": "vmedia", "mountPath": "/app/vmedia"},
                                {"name": "image-library", "mountPath": "/app/vmedia/images", "readOnly": True},
                                {"name": "screenshots", "mountPath": "/app/screenshots"},
                            ],
                        }
                    ],
                    "volumes": [
                        {"name": "config", "persistentVolumeClaim": {"claimName": f"{base}-config"}},
                        {"name": "vmedia", "persistentVolumeClaim": {"claimName": f"{base}-vmedia"}},
                        {"name": "image-library", "hostPath": {"path": IMAGE_LIBRARY_HOST_PATH, "type": "DirectoryOrCreate"}},
                        {"name": "screenshots", "persistentVolumeClaim": {"claimName": f"{base}-screenshots"}},
                    ],
                },
            },
        },
    }
    upsert(
        f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{base}",
        f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments",
        dep,
    )

    svc = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": base, "namespace": NAMESPACE, "labels": selector},
        "spec": {
            "type": "ClusterIP",
            "selector": selector,
            "ports": [
                {"name": "http", "port": 80, "targetPort": "web", "protocol": "TCP"},
                {"name": "web", "port": 5800, "targetPort": "web", "protocol": "TCP"},
            ],
        },
    }
    upsert(f"/api/v1/namespaces/{NAMESPACE}/services/{base}", f"/api/v1/namespaces/{NAMESPACE}/services", svc)

    ingress_annotations = {"traefik.ingress.kubernetes.io/router.entrypoints": "web"}
    if SESSION_AUTH_MIDDLEWARE:
        ingress_annotations["traefik.ingress.kubernetes.io/router.middlewares"] = SESSION_AUTH_MIDDLEWARE

    ing = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "Ingress",
        "metadata": {
            "name": base,
            "namespace": NAMESPACE,
            "labels": selector,
            "annotations": ingress_annotations,
        },
        "spec": {
            "ingressClassName": INGRESS_CLASS,
            "rules": [
                {
                    "host": session_host(target_id),
                    "http": {
                        "paths": [
                            {
                                "path": "/",
                                "pathType": "Prefix",
                                "backend": {"service": {"name": base, "port": {"number": 80}}},
                            }
                        ]
                    },
                }
            ],
        },
    }
    upsert(
        f"/apis/networking.k8s.io/v1/namespaces/{NAMESPACE}/ingresses/{base}",
        f"/apis/networking.k8s.io/v1/namespaces/{NAMESPACE}/ingresses",
        ing,
    )


def stop_session(target_id):
    base = resource_base(target_id)
    path = f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{base}"
    if k8s_get(path) is not None:
        k8s("PATCH", path, {"spec": {"replicas": 0}}, "application/merge-patch+json")


def delete_session(target_id):
    base = resource_base(target_id)
    k8s_delete(f"/apis/networking.k8s.io/v1/namespaces/{NAMESPACE}/ingresses/{base}")
    k8s_delete(f"/api/v1/namespaces/{NAMESPACE}/services/{base}")
    k8s_delete(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{base}")
    k8s_delete(f"/api/v1/namespaces/{NAMESPACE}/secrets/{secret_name(target_id)}")


def deployment_status(target_id):
    base = resource_base(target_id)
    dep = k8s_get(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{base}")
    if dep is None:
        return {"state": "not-created", "replicas": 0, "ready": 0}
    spec = dep.get("spec") or {}
    status = dep.get("status") or {}
    desired = spec.get("replicas") or 0
    ready = status.get("readyReplicas") or 0
    if desired == 0:
        state = "stopped"
    elif ready >= desired:
        state = "ready"
    else:
        state = "starting"
    return {"state": state, "replicas": desired, "ready": ready}


def read_body(handler):
    length = int(handler.headers.get("Content-Length", "0") or "0")
    if length > 1024 * 128:
        raise ValueError("request too large")
    return handler.rfile.read(length).decode("utf-8")


def created_at_text(value):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(value)))
    except Exception:
        return ""


def page(title, body, status=200):
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light dark; font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
body {{ margin: 0; background: #f7f7f5; color: #1f2933; }}
header {{ padding: 18px 24px; background: #12212f; color: white; }}
main {{ max-width: 1180px; margin: 0 auto; padding: 24px; }}
h1 {{ font-size: 20px; margin: 0; }}
h2 {{ font-size: 16px; margin: 24px 0 12px; }}
table {{ width: 100%; border-collapse: collapse; background: white; border: 1px solid #d8dee4; }}
th, td {{ padding: 10px 12px; border-bottom: 1px solid #e5e7eb; text-align: left; font-size: 14px; vertical-align: top; }}
th {{ background: #eef2f7; font-weight: 650; }}
form.inline {{ display: inline; }}
button, input, select {{ font: inherit; }}
button {{ border: 1px solid #24384b; background: #24384b; color: white; padding: 7px 10px; border-radius: 6px; cursor: pointer; }}
a.button-link {{ display: inline-block; border: 1px solid #24384b; background: white; color: #24384b; padding: 7px 10px; border-radius: 6px; text-decoration: none; }}
button.secondary {{ background: white; color: #24384b; }}
button.danger {{ background: #8b1e1e; border-color: #8b1e1e; }}
input, select {{ width: 100%; box-sizing: border-box; padding: 8px 10px; border: 1px solid #c9d1d9; border-radius: 6px; background: white; color: #111827; }}
label {{ display: grid; gap: 6px; }}
fieldset {{ border: 1px solid #d8dee4; background: white; border-radius: 8px; padding: 16px; margin: 0 0 14px; }}
legend {{ padding: 0 6px; font-weight: 700; }}
.form-head {{ display: flex; justify-content: space-between; gap: 12px; align-items: center; margin-bottom: 12px; }}
.required {{ color: #a12622; font-weight: 700; }}
.optional {{ color: #687385; font-weight: 600; }}
.hint {{ color: #687385; font-size: 12px; line-height: 1.45; }}
.preview {{ background: #eef2f7; border: 1px solid #d8dee4; border-radius: 6px; padding: 8px 10px; font-size: 13px; word-break: break-all; }}
pre {{ white-space: pre-wrap; word-break: break-word; max-height: 260px; overflow: auto; margin: 0; background: #111827; color: #e5e7eb; border-radius: 6px; padding: 10px; font-size: 12px; }}
.grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
.span2 {{ grid-column: span 2; }}
.actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
.notice {{ padding: 12px; background: #fff8d6; border: 1px solid #e7d27c; border-radius: 6px; margin-bottom: 14px; }}
.error {{ padding: 12px; background: #fde8e8; border: 1px solid #f3b3b3; border-radius: 6px; }}
.ok {{ padding: 12px; background: #e8f5e9; border: 1px solid #a5d6a7; border-radius: 6px; }}
.muted {{ color: #687385; }}
a {{ color: #0f5f8c; }}
@media (max-width: 760px) {{ .grid {{ grid-template-columns: 1fr; }} .span2 {{ grid-column: span 1; }} table {{ display: block; overflow-x: auto; }} }}
</style>
<script>
function ikvmSlug(value) {{
  let slug = (value || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  if (!slug) return "target-auto";
  if (/^[0-9]/.test(slug)) slug = "bmc-" + slug;
  return slug.slice(0, 40).replace(/-+$/g, "") || "target-auto";
}}
function updatePreview() {{
  const id = document.querySelector("[name=id]");
  const name = document.querySelector("[name=name]");
  const host = document.querySelector("[name=host]");
  const preview = document.querySelector("[data-session-preview]");
  if (!preview) return;
  const raw = id.value || name.value || (host.value ? "ip-" + host.value : "");
  preview.textContent = "https://ikvm-" + ikvmSlug(raw) + ".jditco.ltd/";
}}
window.addEventListener("input", updatePreview);
window.addEventListener("DOMContentLoaded", updatePreview);
</script>
</head>
<body><header><h1>Supermicro iKVM Panel</h1></header><main>{body}</main></body></html>""".encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "ikvm-panel/20260723"

    def log_message(self, fmt, *args):
        sys.stdout.write("%s - %s\n" % (self.address_string(), fmt % args))

    def unauthorized(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="iKVM Panel"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def check_auth(self):
        value = self.headers.get("Authorization", "")
        prefix = "Basic "
        if not value.startswith(prefix):
            return False
        try:
            raw = base64.b64decode(value[len(prefix) :]).decode("utf-8")
        except Exception:
            return False
        return raw == f"{PANEL_USERNAME}:{PANEL_PASSWORD}"

    def send_html(self, title, body, status=200):
        data = page(title, body, status)
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location="/"):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/healthz", "/readyz"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok\n")
            return
        if not self.check_auth():
            return self.unauthorized()
        media_match = re.match(r"^/targets/([a-z0-9][-a-z0-9]*)/media$", parsed.path)
        if media_match:
            try:
                target_id = media_match.group(1)
                targets = load_targets()
                target = target_by_id(targets, target_id)
                if target is None:
                    return self.send_html("Not found", "<div class='error'>target not found</div>", 404)

                image_rows = []
                for item in list_images():
                    image_rows.append(
                        "<tr>"
                        f"<td><strong>{html.escape(item['name'])}</strong></td>"
                        f"<td>{html.escape(human_size(item['size']))}</td>"
                        f"<td>{html.escape(created_at_text(item['mtime']))}</td>"
                        "</tr>"
                    )
                if not image_rows:
                    image_rows.append("<tr><td colspan='3' class='muted'>镜像库暂无文件。</td></tr>")

                download_rows = []
                for entry in target.get("downloads", []):
                    pod = entry.get("pod", "")
                    phase = pod_phase(pod) if pod else "Unknown"
                    log = pod_log_tail(pod) if pod and phase not in ("deleted",) else ""
                    download_rows.append(
                        "<tr>"
                        f"<td><strong>{html.escape(entry.get('file') or '')}</strong><br><span class='muted'>{html.escape(pod)}</span></td>"
                        f"<td>{html.escape(POD_PHASE_TEXT.get(phase, phase))}<br><span class='muted'>{html.escape(created_at_text(entry.get('created_at')))}</span></td>"
                        f"<td>{html.escape(str(entry.get('threads') or ''))}</td>"
                        f"<td><pre>{html.escape(log or '-')}</pre></td>"
                        "<td>"
                        f"<form class='inline' method='post' action='/targets/{quote(target_id)}/downloads/{quote(pod)}/delete'><button class='secondary'>清理记录</button></form>"
                        "</td></tr>"
                    )
                if not download_rows:
                    download_rows.append("<tr><td colspan='5' class='muted'>还没有下载任务。</td></tr>")

                thread_values = [1, 2, 4, 6, 8, 12, 16]
                selected_threads = min(4, DOWNLOAD_MAX_THREADS)
                thread_options = "".join(
                    f"<option value='{n}'{' selected' if n == selected_threads else ''}>{n} 线程</option>"
                    for n in thread_values
                    if n <= DOWNLOAD_MAX_THREADS
                )
                selected_media = sanitize_media_choice(target.get("media_image") or "")
                st = deployment_status(target_id)
                body = f"""
<p><a href="/">返回目标列表</a></p>
<div class="notice">镜像库路径是 K3s worker VM 数据盘子目录 <code>{html.escape(IMAGE_LIBRARY_HOST_PATH)}</code>；容器只挂载这个子目录，不挂载 PVE 宿主机数据盘，也不使用容器临时层保存镜像。</div>
<h2>{html.escape(target.get('name') or target_id)} CD-ROM 镜像</h2>
<form method="post" action="/targets/{quote(target_id)}/media/select">
  <fieldset>
    <legend>CD-ROM 预选</legend>
    <div class="grid">
      <label class="span2"><span>已下载镜像 <span class="optional">下拉选择</span></span><select name="media_image">{image_select_options(selected_media)}</select><span class="hint">启动或重启会话后，所选镜像会以 selected-cdrom.iso/img 出现在 Virtual Media 目录。</span></label>
      <label><span>应用方式 <span class="optional">下拉选择</span></span><select name="apply"><option value="restart">保存并重建会话</option><option value="save">只保存</option></select><span class="hint">当前会话状态：{html.escape(STATE_TEXT.get(st['state'], st['state']))}</span></label>
    </div>
  </fieldset>
  <p><button>保存 CD-ROM 选择</button></p>
</form>
<h2>下载镜像</h2>
<form method="post" action="/targets/{quote(target_id)}/media/download">
  <fieldset>
    <legend>下载到镜像库</legend>
    <div class="grid">
      <label class="span2"><span>镜像下载地址 <span class="required">必填</span></span><input name="url" placeholder="https://example.com/os.iso" required><span class="hint">支持 HTTP/HTTPS；源站支持 Range 时按线程数分片下载。</span></label>
      <label><span>保存文件名 <span class="optional">可选</span></span><input name="filename" placeholder="留空自动使用 URL 文件名"></label>
      <label><span>下载线程 <span class="optional">下拉选择</span></span><select name="threads">{thread_options}</select></label>
    </div>
  </fieldset>
  <p><button>开始下载</button></p>
</form>
<h2>镜像库</h2>
<table>
<thead><tr><th>文件</th><th>大小</th><th>更新时间</th></tr></thead>
<tbody>{''.join(image_rows)}</tbody>
</table>
<h2>下载任务</h2>
<table>
<thead><tr><th>文件</th><th>状态</th><th>线程</th><th>日志/进度</th><th>操作</th></tr></thead>
<tbody>{''.join(download_rows)}</tbody>
</table>
"""
                return self.send_html("iKVM Media", body)
            except Exception as exc:
                return self.send_html("Error", f"<div class='error'>{html.escape(str(exc))}</div>", 500)
        if parsed.path != "/":
            return self.send_html("Not found", "<div class='error'>Not found</div>", 404)
        try:
            targets = load_targets()
            rows = []
            for item in targets:
                target_id = item["id"]
                st = deployment_status(target_id)
                url = f"https://{session_host(target_id)}/"
                state_text = STATE_TEXT.get(st["state"], st["state"])
                rows.append(
                    "<tr>"
                    f"<td><strong>{html.escape(item.get('name') or target_id)}</strong><br><span class='muted'>{html.escape(target_id)}</span></td>"
                    f"<td>{html.escape(item.get('host') or '')}</td>"
                    f"<td>{html.escape(state_text)}<br><span class='muted'>{st['ready']}/{st['replicas']} Ready</span><br><span class='muted'>CD-ROM: {html.escape(item.get('media_image') or '未预选')}</span></td>"
                    f"<td><a href='{html.escape(url)}' target='_blank' rel='noopener'>{html.escape(url)}</a></td>"
                    "<td><div class='actions'>"
                    f"<form class='inline' method='post' action='/targets/{quote(target_id)}/start'><button>启动</button></form>"
                    f"<a class='button-link' href='/targets/{quote(target_id)}/media'>镜像</a>"
                    f"<form class='inline' method='post' action='/targets/{quote(target_id)}/stop'><button class='secondary'>停止</button></form>"
                    f"<form class='inline' method='post' action='/targets/{quote(target_id)}/delete'><button class='danger'>删除</button></form>"
                    "</div></td></tr>"
                )
            if not rows:
                rows.append("<tr><td colspan='5' class='muted'>还没有配置 BMC 目标。</td></tr>")
            body = f"""
<div class="notice">面板已启用登录保护；BMC 登录凭据只写入 Kubernetes Secret，不会在列表中显示。</div>
<h2>BMC 目标</h2>
<table>
<thead><tr><th>目标</th><th>BMC/IPMI 地址</th><th>状态</th><th>会话地址</th><th>操作</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
<h2>添加或更新目标</h2>
<form method="post" action="/targets">
  <fieldset>
    <legend>基础信息</legend>
    <div class="grid">
      <label class="span2"><span>目标名称 <span class="required">必填</span></span><input name="name" placeholder="例如：深圳 PVE 203" required></label>
      <label><span>目标 ID <span class="optional">可选</span></span><input name="id" placeholder="留空自动生成" pattern="[a-z0-9]([-a-z0-9]*[a-z0-9])?"><span class="hint">用于生成会话域名，只允许小写字母、数字和连字符。</span></label>
      <label class="span2"><span>BMC/IPMI 地址 <span class="required">必填</span></span><input name="host" placeholder="例如：10.20.81.101 或 ipmi.example.com" required><span class="hint">深圳 K3s 通过 ROS-Gateway 访问 10.20.81.0/24；101-104 是 IPMI，201/202/204 是 ESXi，203 是 PVE。</span></label>
      <label><span>会话域名预览</span><div class="preview" data-session-preview>https://ikvm-target-auto.jditco.ltd/</div></label>
    </div>
  </fieldset>
  <fieldset>
    <legend>登录凭据</legend>
    <div class="grid">
      <label><span>IPMI 用户名 <span class="required">必填</span></span><input name="user" autocomplete="off" required></label>
      <label><span>IPMI 密码 <span class="required">新增必填</span></span><input name="pass" type="password" autocomplete="new-password"><span class="hint">更新已有目标时可留空，系统会保留原密码。</span></label>
      <label><span>显示分辨率 <span class="optional">下拉选择</span></span><select name="display">{display_select_options()}</select></label>
      <label><span>CD-ROM 镜像 <span class="optional">下拉选择</span></span><select name="media_image">{image_select_options()}</select><span class="hint">镜像来自 worker VM 数据盘专用目录，不来自容器临时层。</span></label>
    </div>
  </fieldset>
  <fieldset>
    <legend>保存后操作</legend>
    <div class="grid">
      <label><span>动作 <span class="optional">下拉选择</span></span><select name="post_action"><option value="start">保存并启动会话</option><option value="save">只保存，不启动</option></select></label>
    </div>
  </fieldset>
  <p><button>保存目标</button></p>
</form>
"""
            self.send_html("Supermicro iKVM Panel", body)
        except Exception as exc:
            self.send_html("Error", f"<div class='error'>{html.escape(str(exc))}</div>", 500)

    def do_POST(self):
        if not self.check_auth():
            return self.unauthorized()
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/targets":
                data = parse_qs(read_body(self), keep_blank_values=True)
                raw_id = (data.get("id", [""])[0] or "").strip().lower()
                name = (data.get("name", [""])[0] or "").strip()
                host = (data.get("host", [""])[0] or "").strip()
                target_id = slugify_target_id(raw_id, name, host)
                if not ID_RE.match(target_id):
                    raise ValueError("目标 ID 无效：只能使用小写字母、数字和连字符，长度不超过 40。")
                display = (data.get("display", [""])[0] or "").strip().lower()
                width, height = split_display(display)
                targets = load_targets()
                existing = target_by_id(targets, target_id)
                password = data.get("pass", [""])[0]
                if existing and not password:
                    password = existing.get("pass", "")
                if not password:
                    raise ValueError("新增目标必须填写 IPMI 密码；更新已有目标时可以留空。")
                media_image = sanitize_media_choice(data.get("media_image", [""])[0] or "")
                item = {
                    "id": target_id,
                    "name": name,
                    "host": host,
                    "user": (data.get("user", [""])[0] or "").strip(),
                    "pass": password,
                    "width": width,
                    "height": height,
                    "media_image": media_image,
                    "updated_at": int(time.time()),
                }
                if existing and existing.get("downloads"):
                    item["downloads"] = existing.get("downloads", [])
                if not item["name"] or not item["host"] or not item["user"]:
                    raise ValueError("目标名称、BMC/IPMI 地址、IPMI 用户名都是必填项。")
                if existing:
                    targets = [item if t.get("id") == target_id else t for t in targets]
                else:
                    targets.append(item)
                save_targets(targets)
                if data.get("post_action", ["start"])[0] == "start":
                    ensure_session(item)
                return self.redirect("/")

            media_download_match = re.match(r"^/targets/([a-z0-9][-a-z0-9]*)/media/download$", parsed.path)
            if media_download_match:
                target_id = media_download_match.group(1)
                targets = load_targets()
                target = target_by_id(targets, target_id)
                if target is None:
                    raise ValueError("target not found")
                data = parse_qs(read_body(self), keep_blank_values=True)
                url = (data.get("url", [""])[0] or "").strip()
                filename = (data.get("filename", [""])[0] or "").strip()
                threads = parse_download_threads(data.get("threads", ["4"])[0])
                start_media_download(target, url, filename, threads)
                return self.redirect(f"/targets/{quote(target_id)}/media")

            media_select_match = re.match(r"^/targets/([a-z0-9][-a-z0-9]*)/media/select$", parsed.path)
            if media_select_match:
                target_id = media_select_match.group(1)
                data = parse_qs(read_body(self), keep_blank_values=True)
                media_image = sanitize_media_choice(data.get("media_image", [""])[0] or "")
                targets = load_targets()
                target = target_by_id(targets, target_id)
                if target is None:
                    raise ValueError("target not found")
                target["media_image"] = media_image
                target["updated_at"] = int(time.time())
                save_targets(targets)
                if data.get("apply", ["restart"])[0] == "restart":
                    ensure_session(target)
                return self.redirect(f"/targets/{quote(target_id)}/media")

            delete_download_match = re.match(r"^/targets/([a-z0-9][-a-z0-9]*)/downloads/([a-z0-9][-a-z0-9]*)/delete$", parsed.path)
            if delete_download_match:
                target_id, pod_name = delete_download_match.group(1), delete_download_match.group(2)
                delete_download(target_id, pod_name)
                return self.redirect(f"/targets/{quote(target_id)}/media")

            match = re.match(r"^/targets/([a-z0-9][-a-z0-9]*)/(start|stop|delete)$", parsed.path)
            if not match:
                return self.send_html("Not found", "<div class='error'>Not found</div>", 404)
            target_id, action = match.group(1), match.group(2)
            targets = load_targets()
            target = target_by_id(targets, target_id)
            if target is None:
                raise ValueError("target not found")
            if action == "start":
                ensure_session(target)
            elif action == "stop":
                stop_session(target_id)
            elif action == "delete":
                delete_session(target_id)
                targets = [t for t in targets if t.get("id") != target_id]
                save_targets(targets)
            return self.redirect("/")
        except Exception as exc:
            self.send_html("Error", f"<div class='error'>{html.escape(str(exc))}</div>", 500)


def main():
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    print(f"ikvm panel listening on :8080 namespace={NAMESPACE}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
