# IPMI ManageNet

This repository contains the Kysion IPMI/Supermicro iKVM management panel used to launch per-target Supermicro Java iKVM browser sessions on Kubernetes.

## Upstream

The runtime iKVM container comes from:

```text
https://github.com/MisterCalvin/supermicro-java-ikvm.git
```

Runtime image:

```text
ghcr.io/mistercalvin/supermicro-java-ikvm:latest
```

## Local Components

- `panel.py`: Kubernetes-backed management panel.
- `deploy/ikvm-panel.yaml`: namespace, RBAC, panel Deployment, Service and Ingress.
- `deploy/ikvm-session-auth-middleware.yaml`: Traefik Middleware for protecting per-target session hostnames. The referenced Secret is intentionally not included.
- `deploy/supermicro-java-ikvm-placeholder.yaml`: non-running placeholder manifest for the base iKVM container.
- `docs/deployment-report-20260723.md`: non-secret deployment and operations notes.

## Runtime Model

- Main panel hostname: `impi.jditco.ltd`.
- Session hostname pattern: `ikvm-{id}.jditco.ltd`.
- Namespace: `ops-supermicro-ikvm`.
- Each BMC target gets its own Deployment, Service, PVCs, Secret and Ingress.
- BMC credentials are stored only in Kubernetes Secrets and must not be committed.
- The image library lives on the K3s worker data disk at `/srv/k3s-data/ikvm/images`.
- Session Pods mount the image library read-only and copy the selected ISO/IMG into the session vmedia PVC as a real file, for example `/app/vmedia/selected-cdrom.iso`.

## Virtual Media Note

Supermicro Java iKVM did not reliably open ISO symlinks during live testing. Do not use:

```text
selected-cdrom.iso -> images/<file>.iso
```

Use a real file in the session vmedia PVC instead. The current `panel.py` does this automatically when a session is created or rebuilt.

## Deploy Notes

Create the panel ConfigMap from the current source before applying the panel manifest:

```bash
kubectl -n ops-supermicro-ikvm create configmap ikvm-panel-app \
  --from-file=panel.py=panel.py \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl apply -f deploy/ikvm-panel.yaml
kubectl apply -f deploy/ikvm-session-auth-middleware.yaml
```

Required runtime secrets such as `ikvm-panel-auth`, `ikvm-session-basic-auth`, and BMC target credentials must be created through a secure operator path.
