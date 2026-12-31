"""Shared settings for the architecture diagrams (diagrams-as-code, rendered with Graphviz)."""

import os
import shutil
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent

# winget installs Graphviz without adding it to PATH; find dot.exe in the default location.
WINDOWS_GRAPHVIZ = Path(r"C:\Program Files\Graphviz\bin")
if shutil.which("dot") is None and WINDOWS_GRAPHVIZ.exists():
    os.environ["PATH"] = f"{WINDOWS_GRAPHVIZ}{os.pathsep}{os.environ['PATH']}"

GRAPH_ATTR = {
    "fontsize": "22",
    "fontname": "Helvetica",
    "labelloc": "t",
    "pad": "0.4",
    "nodesep": "0.7",
    "ranksep": "1.0",
    "splines": "spline",
}
NODE_ATTR = {"fontsize": "12", "fontname": "Helvetica"}
EDGE_ATTR = {"fontsize": "11", "fontname": "Helvetica", "color": "#545b64"}

# Clusters
AWS_CLUSTER = {"bgcolor": "#f7f9fc", "pencolor": "#232f3e", "fontsize": "15", "style": "rounded"}
SUB_CLUSTER = {"bgcolor": "#ffffff", "pencolor": "#8c97a7", "fontsize": "13", "style": "rounded"}
HOURLY_CLUSTER = {"bgcolor": "#fff4e5", "pencolor": "#ec7211", "fontsize": "13", "style": "rounded"}
PLANNED_CLUSTER = {
    "bgcolor": "#ffffff",
    "pencolor": "#8c97a7",
    "fontsize": "13",
    "style": "rounded,dashed",
}
EXTERNAL_CLUSTER = {
    "bgcolor": "#f2f2f2",
    "pencolor": "#8c97a7",
    "fontsize": "13",
    "style": "rounded",
}

# Edges
BUILT = {"color": "#232f3e", "penwidth": "1.6"}
PLANNED = {"color": "#8c97a7", "style": "dashed"}
