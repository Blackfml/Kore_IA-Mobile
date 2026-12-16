#!/usr/bin/env python3
"""Converte um trace do DevTools em um relatorio comparavel (Chrome Trace Event).

O Kore ja coleta traces pelo DevTools, mas o resultado so vivia em prosa. Aqui
a medicao vira um artefato: um JSON com os mesmos eixos que o app-lab do terax
usa (long tasks, tempo de JS, layout/style/paint, self time do CPU profile).

Uso:
    python3 scripts/performance/trace_report.py Trace.json --out base.json
    python3 scripts/performance/trace_report.py --compare base.json candidate.json

Nao executa o app, nao faz rede e nao interpreta o conteudo do trace como
instrucoes: eventos sao dados. Nao prova ganho por si so; compares exige
repeticoes e mediana, como no guia de performance do Electron.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

LONG_TASK_US = 50_000
RENDER_EVENTS = (
    "RunTask",
    "UpdateLayoutTree",
    "Layout",
    "Paint",
    "RasterTask",
    "Commit",
    "EvaluateScript",
    "v8.compile",
)


def load_events(path: Path) -> list[dict[str, Any]]:
    """Aceita tanto a lista crua quanto o envelope {traceEvents: [...]}."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        events = raw
    elif isinstance(raw, dict):
        events = raw.get("traceEvents", [])
    else:
        raise ValueError(f"trace inesperado em {path}")
    return [e for e in events if isinstance(e, dict)]


def _ms(microseconds: float) -> float:
    return round(microseconds / 1000, 3)


def _hotspot_key(data: dict[str, Any]) -> tuple[str, str, int] | None:
    name = data.get("functionName") or data.get("function_name") or "(anonymous)"
    if not isinstance(name, str):
        name = "(anonymous)"
    url = str(data.get("url") or "")
    # /kore.js?t=token muda a cada reload; o cache-buster nao e identidade.
    url = url.split("?", 1)[0]
    line = data.get("lineNumber", 0)
    line = line if isinstance(line, int) else 0
    return name, url, line


def analyze(events: list[dict[str, Any]], source: str = "") -> dict[str, Any]:
    timestamps = [e["ts"] for e in events if isinstance(e.get("ts"), (int, float))]
    ends = [
        e["ts"] + e["dur"]
        for e in events
        if isinstance(e.get("ts"), (int, float)) and isinstance(e.get("dur"), (int, float))
    ]
    bounds = [*timestamps, *ends]
    window = {
        "start_us": min(timestamps) if timestamps else 0,
        "end_us": max(bounds) if bounds else 0,
        "duration_ms": _ms(max(bounds) - min(timestamps)) if bounds else 0,
    }

    rendering: dict[str, dict[str, float | int]] = {
        name: {"count": 0, "total_ms": 0.0, "max_ms": 0.0} for name in RENDER_EVENTS
    }
    long_tasks: list[float] = []
    js_calls: dict[tuple[str, str, int], dict[str, Any]] = {}
    self_time: dict[tuple[str, str], int] = {}

    for event in events:
        name = event.get("name")
        dur = event.get("dur")
        if name in rendering and isinstance(dur, (int, float)):
            slot = rendering[name]
            slot["count"] = int(slot["count"]) + 1
            slot["total_ms"] = round(float(slot["total_ms"]) + dur / 1000, 3)
            slot["max_ms"] = max(float(slot["max_ms"]), _ms(dur))

        if name == "RunTask" and isinstance(dur, (int, float)) and dur > LONG_TASK_US:
            long_tasks.append(_ms(dur))

        if name == "FunctionCall" and isinstance(dur, (int, float)):
            data = event.get("args", {}).get("data", {}) if isinstance(event.get("args"), dict) else {}
            key = _hotspot_key(data if isinstance(data, dict) else {})
            if key:
                slot = js_calls.setdefault(key, {"calls": 0, "total_ms": 0.0})
                slot["calls"] += 1
                slot["total_ms"] = round(float(slot["total_ms"]) + dur / 1000, 3)

        if name == "ProfileChunk":
            args = event.get("args")
            profile = args.get("data", {}).get("cpuProfile", {}) if isinstance(args, dict) else {}
            nodes = profile.get("nodes", []) if isinstance(profile, dict) else []
            for node in nodes:
                if not isinstance(node, dict) or not isinstance(node.get("hitCount"), int):
                    continue
                frame = node.get("callFrame", {})
                if not isinstance(frame, dict):
                    continue
                fname = frame.get("functionName") or "(anonymous)"
                url = str(frame.get("url") or "").split("?", 1)[0]
                key = (str(fname), url)
                self_time[key] = self_time.get(key, 0) + node["hitCount"]

    total_hits = sum(self_time.values())
    hotspots = [
        {
            "function": name,
            "url": url,
            "line": line,
            "calls": int(slot["calls"]),
            "total_ms": slot["total_ms"],
        }
        for (name, url, line), slot in js_calls.items()
    ]
    hotspots.sort(key=lambda row: row["total_ms"], reverse=True)

    profile_rows = [
        {
            "function": name,
            "url": url,
            "hits": hits,
            "share_pct": round(100 * hits / total_hits, 2) if total_hits else 0.0,
        }
        for (name, url), hits in self_time.items()
    ]
    profile_rows.sort(key=lambda row: row["hits"], reverse=True)

    return {
        "source": source,
        "events": len(events),
        "window": window,
        "long_tasks": {
            "count": len(long_tasks),
            "max_ms": max(long_tasks) if long_tasks else 0.0,
            "total_ms": round(sum(long_tasks), 3),
        },
        "rendering": rendering,
        "js_calls": hotspots[:20],
        "self_time": profile_rows[:20],
    }


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"trace: {report['source']}",
        f"events: {report['events']}  window: {report['window']['duration_ms']} ms",
        f"long tasks: {report['long_tasks']['count']}  "
        f"max {report['long_tasks']['max_ms']} ms  total {report['long_tasks']['total_ms']} ms",
        "",
        "rendering               count     total ms     max ms",
    ]
    for name, slot in report["rendering"].items():
        if slot["count"]:
            lines.append(f"  {name:<22}{slot['count']:>6}{slot['total_ms']:>12}{slot['max_ms']:>10}")
    lines += ["", "JS calls (total ms)                                   calls   total ms"]
    for row in report["js_calls"][:10]:
        label = f"{row['function']} @ {Path(row['url']).name}:{row['line']}"
        lines.append(f"  {label[:48]:<50}{row['calls']:>6}{row['total_ms']:>11}")
    if report["self_time"]:
        lines += ["", "CPU self time (profile hits)"]
        for row in report["self_time"][:10]:
            label = f"{row['function']} @ {Path(row['url']).name}"
            lines.append(f"  {label[:48]:<50}{row['hits']:>6}{row['share_pct']:>8}%")
    return "\n".join(lines)


def _delta(base: float, candidate: float) -> str:
    if base == 0:
        return "novo" if candidate else "0"
    pct = 100 * (candidate - base) / base
    return f"{pct:+.1f}%"


def compare(base: dict[str, Any], candidate: dict[str, Any]) -> str:
    keys = (
        ("long tasks", lambda r: r["long_tasks"]["count"]),
        ("long task ms", lambda r: r["long_tasks"]["total_ms"]),
        ("FunctionCall ms", lambda r: sum(x["total_ms"] for x in r["js_calls"])),
        ("RunTask ms", lambda r: r["rendering"]["RunTask"]["total_ms"]),
        ("Layout count", lambda r: r["rendering"]["Layout"]["count"]),
        ("Style recalc count", lambda r: r["rendering"]["UpdateLayoutTree"]["count"]),
        ("Paint count", lambda r: r["rendering"]["Paint"]["count"]),
    )
    lines = [
        f"base: {base['source']}",
        f"candidate: {candidate['source']}",
        "",
        f"{'metric':<22}{'base':>12}{'candidate':>12}{'delta':>10}",
    ]
    for label, getter in keys:
        a, b = getter(base), getter(candidate)
        lines.append(f"  {label:<20}{a:>12}{b:>12}{_delta(float(a), float(b)):>10}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", nargs="?", type=Path, help="arquivo Trace-*.json")
    parser.add_argument("--out", type=Path, help="salvar o relatorio JSON")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BASE", "CANDIDATE"))
    args = parser.parse_args(argv)

    if args.compare:
        base = json.loads(args.compare[0].read_text(encoding="utf-8"))
        candidate = json.loads(args.compare[1].read_text(encoding="utf-8"))
        print(compare(base, candidate))
        return 0
    if not args.trace:
        parser.error("informe um trace ou --compare")

    report = analyze(load_events(args.trace), str(args.trace))
    if args.out:
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
