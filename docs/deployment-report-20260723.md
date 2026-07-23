# supermicro-java-ikvm Shenzhen K3s Deployment Report - 2026-07-23

## Scope

- Source repo: `https://github.com/MisterCalvin/supermicro-java-ikvm.git`
- Source commit inspected: `91d62b29d378e883376f3de4d6358572d3872431`
- Target cluster: Shenzhen K3s on `k3s-master-01` / `k3s-worker-01`
- Namespace: `ops-supermicro-ikvm`
- Public hostname: `https://impi.jditco.ltd/`
- Entry mode: Cloudflare Tunnel, no origin public IP exposed in DNS

This report contains no passwords, API tokens, private keys, or BMC credentials.

## K3s Resources - Initial Single Instance

- Manifest: `/data/K3s/manifests/supermicro-java-ikvm-20260723.yaml`
- Manifest SHA256: `80402b206fb5e947d87d52e397550df1c15231b0d585fa34c05a73160ad17461`
- Image smoke manifest: `/data/K3s/manifests/supermicro-java-ikvm-image-smoke-20260723.yaml`
- Image smoke manifest SHA256: `a0887c38a2aff65e2ed3b7b61c6f9b7fda10800e3491fe4d0d58fc238b6aa7fd`

Created resources:

| Kind | Name | Status |
| --- | --- | --- |
| Namespace | `ops-supermicro-ikvm` | Active |
| ConfigMap | `supermicro-java-ikvm-config` | Created |
| PVC | `supermicro-java-ikvm-config` | Pending, expected until Pod is scheduled |
| PVC | `supermicro-java-ikvm-vmedia` | Pending, expected until Pod is scheduled |
| PVC | `supermicro-java-ikvm-screenshots` | Pending, expected until Pod is scheduled |
| Deployment | `supermicro-java-ikvm` | Created with `replicas=0` |
| Service | `supermicro-java-ikvm` | ClusterIP `10.43.8.117`, ports `80/5800/5900` |

This initial single-instance placeholder was later removed after the selected multi-instance panel mode was deployed.

## K3s Resources - Multi Instance Panel

- Panel source: `/data/K3s/artifacts/supermicro-java-ikvm-20260723/panel.py`
- Panel source SHA256: `5fa72ba13597a706aeaf2dab66a928912778b4e60a35edc40971164b0ccf092c`
- Panel manifest: `/data/K3s/manifests/supermicro-java-ikvm-panel-20260723.yaml`
- Panel manifest SHA256: `b09bea8c5801b8d4c01cb59b0638ee8e21977952d5b0f68eab6ff159e7928ca5`

Created resources:

| Kind | Name | Status |
| --- | --- | --- |
| ServiceAccount | `ikvm-panel` | Created |
| Role | `ikvm-panel` | Namespace-scoped Kubernetes resource management only |
| RoleBinding | `ikvm-panel` | Bound to `ServiceAccount/ikvm-panel` |
| Secret | `ikvm-panel-auth` | Stores panel login, not printed |
| Secret | `ikvm-targets` | Stores BMC target list, initially empty |
| ConfigMap | `ikvm-panel-app` | Stores panel controller source |
| Deployment | `ikvm-panel` | `1/1` Ready |
| Service | `ikvm-panel` | ClusterIP, port `80` |
| Ingress | `ikvm-panel` | Host `impi.jditco.ltd`, Traefik |

Panel behavior:

- Main panel URL: `https://impi.jditco.ltd/`
- Session URL template: `https://ikvm-<target-id>.jditco.ltd/`
- Each BMC target gets an independent iKVM Deployment, Service, Secret, PVCs, and Ingress when started from the panel.
- `5900` VNC is not published through Cloudflare; sessions publish Web UI on HTTPS only.

## Virtual Media Image Library

Updated on 2026-07-23:

- The image download/library feature stores ISO/IMG files on the K3s worker VM data disk only.
- Actual storage path: `k3s-worker-01:/srv/k3s-data/ikvm/images`.
- The path is backed by the worker VM data disk `/dev/sdb1` mounted at `/srv/k3s-data`; observed capacity is `300G`, with about `287G` free during verification.
- The PVE host data disk is not mounted into any Pod.
- The whole worker VM data disk is not mounted into any Pod; only the dedicated child directory `/srv/k3s-data/ikvm/images` is exposed.
- `ikvm-panel` mounts the image library at `/image-library` read-only.
- Session Pods mount the image library at `/app/vmedia/images` read-only, then copy the selected image into their own `vmedia` PVC as a real file such as `/app/vmedia/selected-cdrom.iso` for CD-ROM selection.
- Download Pods mount only the same image-library child directory as `/images` and write downloaded files there.
- The panel supports URL-based image download with bounded parallelism, lists completed files, and exposes the downloaded images as the CD-ROM dropdown options.

Updated on 2026-07-23 after live iKVM testing:

- Symlink-based CD-ROM selection was rejected by the Supermicro Java iKVM UI with `can not open ISO image File`, even though the container user could read the symlink target.
- The live panel controller was changed to copy the selected library image into the session `vmedia` PVC as a real file, for example `/app/vmedia/selected-cdrom.iso`.
- `pve-101` was repaired live by replacing the symlink with a real `selected-cdrom.iso` file owned by `app:app`.
- Future session rebuilds should keep this copy-based behavior; do not revert to symlink-based virtual media selection.

Storage guardrail:

- Do not change this to `hostPath: /data`, `hostPath: /srv/k3s-data`, or any PVE host `/data` path. If more capacity is needed, expand the worker VM data disk or create a dedicated PVC/storage path, then mount only the application-specific subdirectory.

## Image

- Image: `ghcr.io/mistercalvin/supermicro-java-ikvm:latest`
- Digest observed on both K3s nodes: `sha256:914a8d71341d7bd4c6875d4a9ed3790389599d494a5b34ee6982bc7dc57ea204`
- Platform: `linux/386`
- Size observed by containerd: `113.7 MiB`
- Pulled on:
  - `k3s-master-01`
  - `k3s-worker-01`

Image smoke result:

- Temporary Pod ran on `k3s-worker-01`.
- `java -version` succeeded.
- Java version: `OpenJDK 1.8.0_392`, Zulu 32-bit runtime.
- Temporary smoke Pod was deleted after verification.

## Cloudflare

- Zone: `jditco.ltd`
- Reused tunnel: `gitea-jditco-k3s-sz`
- Tunnel ID: `8165cab7-115c-4795-8066-5c32651a794d`
- DNS record: `impi.jditco.ltd` CNAME to `8165cab7-115c-4795-8066-5c32651a794d.cfargotunnel.com`, proxied
- Tunnel ingress:
  - `gitea.jditco.ltd -> http://gitea-http.gitea-prod.svc.cluster.local:3000`
  - `impi.jditco.ltd -> http://traefik.kube-system.svc.cluster.local:80`
  - `*.jditco.ltd -> http://traefik.kube-system.svc.cluster.local:80`
  - fallback: `http_status:404`
- Cloudflare backup before change: `/data/K3s/artifacts/supermicro-java-ikvm-20260723/cf-backup-jditco-impi-20260723113208.json`
- Cloudflare backup before panel mode switch: `/data/K3s/artifacts/supermicro-java-ikvm-20260723/cf-backup-jditco-impi-panel-20260723114433.json`
- Cloudflare backup before wildcard fix: `/data/K3s/artifacts/supermicro-java-ikvm-20260723/cf-backup-jditco-wildcard-fix-20260723114644.json`

## Verification

- `gitea.jditco.ltd`: HTTP `200`, existing Gitea tunnel route still works.
- `impi.jditco.ltd`: unauthenticated HTTP `401`, expected because panel login is enabled.
- `impi.jditco.ltd/healthz`: HTTP `200`.
- `impi.jditco.ltd`: authenticated HTTP `200` using the panel Secret.
- `impi.jditco.ltd/targets/pve-101/media`: authenticated HTTP `200`.
- `ikvm-pve-101.jditco.ltd`: unauthenticated HTTP `401`, expected because session BasicAuth is enabled.
- `ikvm-test.jditco.ltd`: HTTP `404`, expected because no session Ingress exists for this test host; TLS is valid.
- `cloudflared-gitea-jditco`: `1/1` Ready, restart `0`.
- `ikvm-panel`: `1/1` Ready, restart `0`.
- Public users do not need to type `:5800`.

## UX Update

Updated on 2026-07-23:

- Panel source SHA256 after form update: `b277cad32a61678f0a6186cfcca4dbedf6ff73ffdffae27e59af537801cf8ebe`
- The target form now marks required fields clearly.
- `目标 ID` is optional and can be auto-generated from target name or BMC host.
- Display resolution is a dropdown with common values.
- Save behavior is a dropdown:
  - save and start session
  - save only
- The form shows the generated session URL preview before submission.
- Session Service generation was checked while updating the form.

Updated on 2026-07-23, IPMI guidance fix:

- Panel source SHA256 after IPMI guidance and session-auth fix: `0349e16c2e2eb9192d4f4f5e1017932504c25d34bbe81c85f7bf28a682822d07`
- The panel BMC/IPMI placeholder was corrected from `10.20.81.201` to `10.20.81.101`.
- Address roles for the `10.20.81.0/24` segment:
  - `10.20.81.101-104`: IPMI/BMC targets for iKVM.
  - `10.20.81.201`, `10.20.81.202`, `10.20.81.204`: ESXi management addresses.
  - `10.20.81.203`: PVE management address.
- Future ESXi-to-PVE replacement should keep iKVM pointed at BMC/IPMI addresses, not hypervisor management addresses.

## IPMI Network Access

Updated on 2026-07-23:

- Shenzhen K3s now reaches `10.20.81.0/24` through the Shenzhen PVE ROS-Gateway, not through the old `10.68.72.1` path.
- ROS-Gateway owns `10.20.81.250/24` on the shared LAN-facing interface for this access path.
- The old ROS-Gateway static route `VIA104-ESXI-10.20.81 -> 10.68.72.1` is disabled.
- Dedicated ROS-Gateway source NAT rules are installed before the broad private-network no-NAT rule:
  - K3s node sources `10.68.76.44/31 -> 10.20.81.0/24` SNAT to `10.20.81.250`.
  - Pod CIDR `10.42.0.0/16 -> 10.20.81.0/24` SNAT to `10.20.81.250`; current traffic normally hits the node rule because flannel already masquerades Pod egress to the node IP.
- K3s node routes remain default via `10.68.79.254`; no persistent route via `10.68.72.1` remains on the K3s nodes.

Measured from ROS-Gateway with source `10.20.81.250`:

| Target | Role | ICMP |
| --- | --- | --- |
| `10.20.81.101` | IPMI | 0% loss, sub-ms |
| `10.20.81.102` | IPMI | 0% loss, sub-ms |
| `10.20.81.103` | IPMI | 0% loss, sub-ms |
| `10.20.81.104` | IPMI | 0% loss, sub-ms |
| `10.20.81.201` | ESXi | 0% loss |
| `10.20.81.202` | ESXi | not reachable during this smoke |
| `10.20.81.203` | PVE | not reachable during this smoke |
| `10.20.81.204` | ESXi | 0% loss |

Measured from a K3s Pod:

| Target | Role | TCP 80 | TCP 443 | TCP 623 |
| --- | --- | --- | --- | --- |
| `10.20.81.101` | IPMI | OK | OK | OK |
| `10.20.81.102` | IPMI | OK | OK | OK |
| `10.20.81.103` | IPMI | OK | OK | OK |
| `10.20.81.104` | IPMI | OK | OK | OK |
| `10.20.81.201` | ESXi | OK | OK | timeout |
| `10.20.81.202` | ESXi | timeout | host unreachable | timeout |
| `10.20.81.203` | PVE | timeout | host unreachable | timeout |
| `10.20.81.204` | ESXi | OK | OK | timeout |

## Target Onboarding

Use the panel to add a BMC target. The target ID becomes the session hostname:

```bash
target ID: server-a
session URL: https://ikvm-server-a.jditco.ltd/
```

If direct Kubernetes onboarding is needed instead of the web panel, edit the `ikvm-targets` Secret through a secure operator path; do not store BMC credentials in Git or public runbooks.

## Cleanup

- The earlier single-instance placeholder Deployment, Service, and PVCs were removed after multi-instance panel mode became active.

## Security Notes

- `5800` Web UI is mapped to public HTTPS `443` through Cloudflare.
- Main panel has HTTP Basic authentication backed by Kubernetes Secret `ikvm-panel-auth`.
- Session hostnames such as `ikvm-pve-101.jditco.ltd` are protected by Traefik BasicAuth middleware `ops-supermicro-ikvm/ikvm-session-basic-auth`, backed by Kubernetes Secret `ikvm-session-basic-auth`.
- The session BasicAuth Secret was generated from the existing panel login Secret inside the cluster; no plaintext credential or htpasswd hash is stored in this report.
- Verification after enabling session auth:
  - `https://ikvm-pve-101.jditco.ltd/` without credentials: HTTP `401`.
  - `https://ikvm-pve-101.jditco.ltd/` with the panel login credentials: HTTP `200`.
- `5900` VNC is not exposed by Cloudflare.
- The Cloudflare wildcard is `*.jditco.ltd` so session domains stay at one DNS label before `jditco.ltd`; this avoids the TLS coverage issue seen with `*.impi.jditco.ltd`.
