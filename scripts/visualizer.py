#!/usr/bin/env python3
"""
Pokédex Cloud — Visualizador Web Multi-Clúster Kubernetes (k3d-dev & k3d-pro)
Uso: python3 scripts/visualizer.py
Abre: http://localhost:8888
"""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8888

CLUSTERS = [
    {
        "id": "dev",
        "title": "Entorno DEV",
        "context": "k3d-dev",
        "namespace": "pokedex-dev",
        "lb_port": 8080,
        "url": "http://app.dev.localhost:8080",
        "accent": "#38bdf8",
    },
    {
        "id": "pro",
        "title": "Entorno PRO",
        "context": "k3d-pro",
        "namespace": "pokedex-pro",
        "lb_port": 8081,
        "url": "http://app.pro.localhost:8081",
        "accent": "#a78bfa",
        "extra_namespace": "monitoring",
    },
]


def kubectl_json(context, args):
    cmd = ["kubectl", "--context", context] + args + ["-o", "json"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if res.returncode != 0:
            return None, res.stderr.strip()
        return json.loads(res.stdout), None
    except Exception as exc:
        return None, str(exc)


def parse_pod(p):
    meta = p.get("metadata", {})
    spec = p.get("spec", {})
    status = p.get("status", {})
    cstatuses = status.get("containerStatuses", [])
    ready_count = sum(1 for c in cstatuses if c.get("ready"))
    total_count = len(spec.get("containers", []))
    restarts = sum(c.get("restartCount", 0) for c in cstatuses)

    state_label = status.get("phase", "Unknown")
    for c in cstatuses:
        waiting = c.get("state", {}).get("waiting", {})
        if waiting.get("reason"):
            state_label = waiting["reason"]
            break

    return {
        "name": meta.get("name", "?"),
        "app": meta.get("labels", {}).get("app", "other"),
        "node": spec.get("nodeName", "sin-asignar"),
        "ip": status.get("podIP", "-"),
        "phase": status.get("phase", "Unknown"),
        "state": state_label,
        "ready": f"{ready_count}/{total_count}",
        "is_ready": ready_count == total_count and total_count > 0 and state_label == "Running",
        "restarts": restarts,
    }


def collect_cluster(cfg):
    ctx = cfg["context"]
    ns = cfg["namespace"]

    nodes_raw, err = kubectl_json(ctx, ["get", "nodes"])
    if err:
        return {**cfg, "online": False, "error": err}

    pods_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "pods"])
    svcs_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "services"])
    deps_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "deployments"])
    sts_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "statefulsets"])
    ing_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "ingress"])
    pdb_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "pdb"])
    pvc_raw, _ = kubectl_json(ctx, ["-n", ns, "get", "pvc"])

    nodes = []
    for n in (nodes_raw or {}).get("items", []):
        meta = n.get("metadata", {})
        status = n.get("status", {})
        labels = meta.get("labels", {})
        role = "control-plane" if "node-role.kubernetes.io/control-plane" in labels else "worker"
        conds = {c["type"]: c["status"] for c in status.get("conditions", [])}
        addrs = {a["type"]: a["address"] for a in status.get("addresses", [])}
        nodes.append({
            "name": meta.get("name", "?"),
            "role": role,
            "ready": conds.get("Ready") == "True",
            "ip": addrs.get("InternalIP", "-"),
            "version": status.get("nodeInfo", {}).get("kubeletVersion", ""),
        })

    pods = [parse_pod(p) for p in (pods_raw or {}).get("items", [])]

    services = []
    for s in (svcs_raw or {}).get("items", []):
        spec = s.get("spec", {})
        ports = [f"{p.get('port')}->{p.get('targetPort')}" for p in spec.get("ports", [])]
        services.append({
            "name": s["metadata"]["name"],
            "type": spec.get("type", "ClusterIP"),
            "cluster_ip": spec.get("clusterIP", "-"),
            "ports": ", ".join(ports),
        })

    workloads = []
    for d in (deps_raw or {}).get("items", []):
        workloads.append({
            "kind": "Deployment",
            "name": d["metadata"]["name"],
            "desired": d.get("spec", {}).get("replicas", 0),
            "ready": d.get("status", {}).get("readyReplicas", 0),
        })
    for st in (sts_raw or {}).get("items", []):
        workloads.append({
            "kind": "StatefulSet",
            "name": st["metadata"]["name"],
            "desired": st.get("spec", {}).get("replicas", 0),
            "ready": st.get("status", {}).get("readyReplicas", 0),
        })

    ingresses = []
    for ing in (ing_raw or {}).get("items", []):
        routes = []
        for rule in ing.get("spec", {}).get("rules", []):
            host = rule.get("host", "*")
            for path in rule.get("http", {}).get("paths", []):
                be = path.get("backend", {}).get("service", {})
                routes.append({
                    "host": host,
                    "path": path.get("path", "/"),
                    "service": be.get("name", "?"),
                    "port": be.get("port", {}).get("number", "?"),
                })
        ingresses.append({"name": ing["metadata"]["name"], "routes": routes})

    pdbs = []
    for pdb in (pdb_raw or {}).get("items", []):
        pdbs.append({
            "name": pdb["metadata"]["name"],
            "minAvailable": pdb.get("spec", {}).get("minAvailable", "-"),
            "currentHealthy": pdb.get("status", {}).get("currentHealthy", 0),
            "disruptionsAllowed": pdb.get("status", {}).get("disruptionsAllowed", 0),
        })

    pvcs = []
    for pvc in (pvc_raw or {}).get("items", []):
        pvcs.append({
            "name": pvc["metadata"]["name"],
            "status": pvc.get("status", {}).get("phase", "?"),
            "capacity": pvc.get("status", {}).get("capacity", {}).get("storage", "-"),
        })

    monitoring_pods = []
    if cfg.get("extra_namespace"):
        mon_raw, _ = kubectl_json(ctx, ["-n", cfg["extra_namespace"], "get", "pods"])
        monitoring_pods = [parse_pod(p) for p in (mon_raw or {}).get("items", [])]

    return {
        **cfg,
        "online": True,
        "nodes": nodes,
        "pods": pods,
        "services": services,
        "workloads": workloads,
        "ingresses": ingresses,
        "pdbs": pdbs,
        "pvcs": pvcs,
        "monitoring_pods": monitoring_pods,
    }


def collect_all():
    with ThreadPoolExecutor(max_workers=2) as pool:
        clusters = list(pool.map(collect_cluster, CLUSTERS))
    return {
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "clusters": clusters,
    }


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Pokédex Cloud — Kubernetes Live Visualizer</title>
<style>
  :root {
    --bg: #0b1120;
    --panel: #111827;
    --card: #1e293b;
    --border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --green: #22c55e;
    --yellow: #eab308;
    --red: #ef4444;
    --blue: #38bdf8;
    --purple: #a78bfa;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    padding: 18px 22px 40px;
  }
  header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    padding-bottom: 16px;
    margin-bottom: 18px;
    border-bottom: 1px solid var(--border);
  }
  .title-wrap h1 { font-size: 1.35rem; font-weight: 700; display: flex; align-items: center; gap: 10px; }
  .pulse {
    width: 10px; height: 10px; border-radius: 50%; background: var(--green);
    box-shadow: 0 0 0 0 rgba(34,197,94,0.7);
    animation: pulse 2s infinite;
  }
  @keyframes pulse {
    0% { box-shadow: 0 0 0 0 rgba(34,197,94,0.7); }
    70% { box-shadow: 0 0 0 10px rgba(34,197,94,0); }
    100% { box-shadow: 0 0 0 0 rgba(34,197,94,0); }
  }
  .subtitle { color: var(--muted); font-size: 0.85rem; margin-top: 3px; }
  .controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .btn {
    background: var(--card); color: var(--text); border: 1px solid var(--border);
    padding: 6px 12px; border-radius: 8px; font-size: 0.82rem; cursor: pointer;
    text-decoration: none; transition: 0.15s;
  }
  .btn:hover { border-color: var(--blue); background: #263449; }
  .timestamp { color: var(--muted); font-size: 0.82rem; font-family: monospace; margin-right: 4px; }

  .grid-clusters {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(560px, 1fr));
    gap: 18px;
  }
  .cluster-box {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .cluster-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid var(--border);
    padding-bottom: 10px;
  }
  .cluster-title { font-size: 1.15rem; font-weight: 700; display: flex; align-items: center; gap: 8px; }
  .tag {
    font-size: 0.72rem; font-family: monospace; padding: 2px 8px;
    border-radius: 999px; background: var(--card); border: 1px solid var(--border); color: var(--muted);
  }
  .tag.ok { border-color: rgba(34,197,94,0.4); color: var(--green); background: rgba(34,197,94,0.1); }
  .tag.warn { border-color: rgba(234,179,8,0.4); color: var(--yellow); background: rgba(234,179,8,0.1); }
  .tag.err { border-color: rgba(239,68,68,0.4); color: var(--red); background: rgba(239,68,68,0.1); }

  .section-label {
    font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.08em;
    color: var(--muted); font-weight: 600; margin-bottom: 6px;
  }

  /* Flujo de red */
  .flow {
    display: flex;
    flex-direction: column;
    gap: 8px;
    background: #0d1526;
    border: 1px dashed var(--border);
    border-radius: 10px;
    padding: 12px;
  }
  .flow-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .arrow { color: var(--muted); font-weight: bold; font-size: 0.9rem; }
  .flow-node {
    background: var(--card); border: 1px solid var(--border); border-radius: 8px;
    padding: 7px 10px; font-size: 0.8rem; min-width: 120px;
  }
  .flow-node .fn-title { font-weight: 600; font-size: 0.8rem; }
  .flow-node .fn-sub { font-family: monospace; font-size: 0.72rem; color: var(--muted); margin-top: 2px; }
  .flow-node.ingress { border-left: 3px solid var(--blue); }
  .flow-node.svc { border-left: 3px solid var(--purple); }
  .flow-node.data { border-left: 3px solid var(--green); }
  .flow-node.pdb { border-left: 3px solid var(--yellow); }

  /* Nodos y Pods */
  .nodes-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 10px;
  }
  .node-card {
    background: #0d1526; border: 1px solid var(--border); border-radius: 10px; padding: 10px;
  }
  .node-head {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 8px; padding-bottom: 6px; border-bottom: 1px solid #1f2937;
  }
  .node-name { font-family: monospace; font-size: 0.78rem; font-weight: 600; }
  .pod-list { display: flex; flex-direction: column; gap: 6px; }
  .pod-item {
    background: var(--card); border: 1px solid var(--border); border-radius: 7px;
    padding: 6px 8px; display: flex; justify-content: space-between; align-items: center; gap: 6px;
  }
  .pod-item.ok { border-left: 3px solid var(--green); }
  .pod-item.warn { border-left: 3px solid var(--yellow); }
  .pod-item.err { border-left: 3px solid var(--red); }
  .pod-name { font-family: monospace; font-size: 0.74rem; word-break: break-all; }
  .pod-meta { font-family: monospace; font-size: 0.68rem; color: var(--muted); }

  /* Monitoring strip */
  .mon-grid { display: flex; flex-wrap: wrap; gap: 6px; }
  .mon-chip {
    background: var(--card); border: 1px solid var(--border); border-radius: 7px;
    padding: 5px 8px; font-family: monospace; font-size: 0.72rem;
    display: flex; align-items: center; gap: 6px;
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  .dot.ok { background: var(--green); }
  .dot.err { background: var(--red); }
</style>
</head>
<body>
  <header>
    <div class="title-wrap">
      <h1><span class="pulse"></span> Pokédex Cloud — Kubernetes Live Topology</h1>
      <div class="subtitle">Visualización en tiempo real de ambos clústeres k3d (nodos, pods, services, ingress, PDB y PVCs)</div>
    </div>
    <div class="controls">
      <span class="timestamp" id="ts">Actualizando...</span>
      <button class="btn" onclick="loadData()">Actualizar ahora</button>
      <a class="btn" href="http://app.dev.localhost:8080" target="_blank">Abrir DEV :8080</a>
      <a class="btn" href="http://app.pro.localhost:8081" target="_blank">Abrir PRO :8081</a>
      <a class="btn" href="http://localhost:3000" target="_blank">Grafana :3000</a>
      <a class="btn" href="http://localhost:9090/alerts" target="_blank">Prometheus :9090</a>
    </div>
  </header>

  <div class="grid-clusters" id="root">Cargando clústeres...</div>

<script>
function podStatusClass(p) {
  if (p.is_ready) return "ok";
  if (p.state === "ContainerCreating" || p.state === "Pending") return "warn";
  return "err";
}

function renderCluster(c) {
  if (!c.online) {
    return `
      <div class="cluster-box">
        <div class="cluster-header">
          <div class="cluster-title" style="color:${c.accent}">${c.title} <span class="tag">${c.context}</span></div>
          <span class="tag err">OFFLINE</span>
        </div>
        <div style="color:#ef4444;font-family:monospace;font-size:0.82rem;">${c.error || "Clúster no accesible"}</div>
      </div>`;
  }

  const appDep = c.workloads.find(w => w.name === "pokedex-app");
  const appSvc = c.services.find(s => s.name === "pokedex-app");
  const dataSvcs = c.services.filter(s => s.name !== "pokedex-app");
  const ingRoutes = c.ingresses.flatMap(i => i.routes);
  const readyPods = c.pods.filter(p => p.is_ready).length;

  const routesHtml = ingRoutes.map(r =>
    `<div>${r.host}<b>${r.path}</b> &rarr; ${r.service}:${r.port}</div>`
  ).join("") || "Sin Ingress";

  const dataHtml = dataSvcs.map(s => `
    <div class="flow-node data">
      <div class="fn-title">Service: ${s.name}</div>
      <div class="fn-sub">${s.cluster_ip} (${s.ports})</div>
    </div>`).join("");

  const pvcHtml = c.pvcs.map(p =>
    `<span class="tag ${p.status === 'Bound' ? 'ok' : 'warn'}">PVC ${p.name} (${p.capacity})</span>`
  ).join(" ");

  const pdbHtml = c.pdbs.map(p => `
    <div class="flow-node pdb">
      <div class="fn-title">PDB: ${p.name}</div>
      <div class="fn-sub">minAvailable=${p.minAvailable} | healthy=${p.currentHealthy} | allowedDisrupt=${p.disruptionsAllowed}</div>
    </div>`).join("");

  const nodesHtml = c.nodes.map(n => {
    const nodePods = c.pods.filter(p => p.node === n.name);
    const podsHtml = nodePods.map(p => `
      <div class="pod-item ${podStatusClass(p)}">
        <div>
          <div class="pod-name">${p.name}</div>
          <div class="pod-meta">IP ${p.ip} · restarts: ${p.restarts}</div>
        </div>
        <span class="tag ${podStatusClass(p)}">${p.ready} ${p.state}</span>
      </div>`).join("") || `<div class="pod-meta">Sin pods de ${c.namespace}</div>`;

    return `
      <div class="node-card">
        <div class="node-head">
          <div>
            <div class="node-name">${n.name}</div>
            <div class="pod-meta">${n.role} · ${n.ip}</div>
          </div>
          <span class="tag ${n.ready ? 'ok' : 'err'}">${n.ready ? 'Ready' : 'NotReady'}</span>
        </div>
        <div class="pod-list">${podsHtml}</div>
      </div>`;
  }).join("");

  const monHtml = c.monitoring_pods && c.monitoring_pods.length ? `
    <div>
      <div class="section-label">Namespace monitoring (${c.monitoring_pods.filter(p => p.is_ready).length}/${c.monitoring_pods.length} Ready)</div>
      <div class="mon-grid">
        ${c.monitoring_pods.map(p => `
          <div class="mon-chip">
            <span class="dot ${p.is_ready ? 'ok' : 'err'}"></span>
            <span>${p.name.replace('monitoring-kube-prometheus-', '')}</span>
            <span style="color:#94a3b8">${p.ready}</span>
          </div>`).join("")}
      </div>
    </div>` : "";

  return `
    <div class="cluster-box" style="border-top: 3px solid ${c.accent}">
      <div class="cluster-header">
        <div class="cluster-title">
          <span style="color:${c.accent}">${c.title}</span>
          <span class="tag">${c.context}</span>
          <span class="tag">ns: ${c.namespace}</span>
        </div>
        <span class="tag ${readyPods === c.pods.length ? 'ok' : 'warn'}">${readyPods}/${c.pods.length} Pods Ready</span>
      </div>

      <div>
        <div class="section-label">Flujo de Red, Servicios y Almacenamiento</div>
        <div class="flow">
          <div class="flow-row">
            <div class="flow-node ingress">
              <div class="fn-title">Host LoadBalancer (:${c.lb_port}) &rarr; Traefik Ingress</div>
              <div class="fn-sub">${routesHtml}</div>
            </div>
            <span class="arrow">&rarr;</span>
            <div class="flow-node svc">
              <div class="fn-title">Service: pokedex-app (${appSvc ? appSvc.type : '-'})</div>
              <div class="fn-sub">${appSvc ? appSvc.cluster_ip + ' (' + appSvc.ports + ')' : '-'}</div>
            </div>
            <span class="arrow">&rarr;</span>
            <div class="flow-node svc">
              <div class="fn-title">Deployment: pokedex-app</div>
              <div class="fn-sub">Réplicas Ready: ${appDep ? appDep.ready + '/' + appDep.desired : '-'}</div>
            </div>
            ${pdbHtml}
          </div>
          <div class="flow-row">
            <span class="arrow">&rdsh; Capa de datos interna:</span>
            ${dataHtml}
          </div>
          <div class="flow-row">${pvcHtml}</div>
        </div>
      </div>

      <div>
        <div class="section-label">Nodos del Clúster y Distribución de Pods</div>
        <div class="nodes-grid">${nodesHtml}</div>
      </div>

      ${monHtml}
    </div>`;
}

async function loadData() {
  try {
    const res = await fetch("/api/state");
    const data = await res.json();
    document.getElementById("ts").textContent = "Última lectura: " + data.timestamp;
    document.getElementById("root").innerHTML = data.clusters.map(renderCluster).join("");
  } catch (e) {
    document.getElementById("ts").textContent = "Error conectando al servidor local";
  }
}

loadData();
setInterval(loadData, 3000);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Evita llenar la terminal con logs cada 3s

    def do_GET(self):
        if self.path == "/api/state":
            payload = json.dumps(collect_all()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(payload)
        else:
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)


if __name__ == "__main__":
    print(f"Visualizador Kubernetes activo en http://localhost:{PORT}  (Ctrl+C para salir)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
