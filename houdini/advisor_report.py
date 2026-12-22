"""Portable, read-only comparison page for Advisor recommendations and tests.

The browser never changes a Houdini scene. It prepares a Python Shell command
for the selected candidate; the Advisor validates and applies that selection.
Only the standard library is required to generate or view this report.
"""

import html
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]


def _relative_url(value, report_directory):
    """Encode local paths as URLs, keeping session media portable where possible."""
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        path = report_directory / path
    path = path.resolve()
    try:
        relative = os.path.relpath(str(path), str(report_directory))
    except ValueError:  # Different Windows drives cannot have a relative path.
        return path.as_uri()
    return quote(relative.replace(os.sep, "/"), safe="/")


def _python_command(manifest_path, candidate_id):
    return (
        "import runpy; _ = runpy.run_path({!r})['choose_candidate']({!r}, {!r})"
        .format(str(ROOT / "houdini/surface_advisor.py"),
                str(manifest_path), str(candidate_id))
    )


def _field(record, *names):
    for name in names:
        value = record.get(name)
        if value is not None:
            return value
    return None


def _history(candidate):
    """Accept the V2 rules schema and the earlier report draft schema."""
    value = candidate.get("historical_measurements")
    if value is None:
        value = candidate.get("historical_performance")
    if not value:
        return []
    rows = value if isinstance(value, list) else [value]
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        frame_range = row.get("frame_range") or []
        first_frame = frame_range[0] if len(frame_range) >= 1 else None
        last_frame = frame_range[1] if len(frame_range) >= 2 else first_frame
        result.append({
            "scene_id": row.get("scene_id"),
            "frame_start": row.get("frame_start", first_frame),
            "frame_end": row.get("frame_end", last_frame),
            "frame_count": row.get("frame_count"),
            "particle_separation": row.get("particle_separation"),
            "renderer_engine": row.get("renderer_engine"),
            "voxel_scale": row.get("voxel_scale"),
            "polygon_adaptivity": row.get("polygon_adaptivity"),
            "levelset_method": row.get("levelset_method"),
            "processing_seconds": _field(row, "processing_seconds", "reconstruction_seconds"),
            "cache_mb_reported": _field(row, "cache_mb_reported", "cache_MB_reported"),
            "render_seconds": row.get("render_seconds"),
            "source": _field(row, "source", "evidence_file", "source_file"),
            "visual_source": row.get("visual_source"),
            "accepted": row.get("accepted"),
            "visual_tier_rank": row.get("visual_tier_rank"),
        })
    return result


def _parameter_summary(candidate):
    mode = candidate.get("output_mode", "")
    label = "Polygon" if mode == "polygon" else "Surface VDB" if mode == "vdb" else mode
    parameters = candidate.get("parameter_overrides") or {}
    parts = [label]
    if "voxelsize" in parameters:
        parts.append("Voxel Scale {}".format(parameters["voxelsize"]))
    if candidate.get("voxel_size") is not None:
        parts.append("voxel size {:.6g}".format(candidate["voxel_size"]))
    if mode == "polygon" and "adaptivity" in parameters:
        parts.append("Adaptivity {}".format(parameters["adaptivity"]))
    if mode == "vdb" and candidate.get("levelset_method") is not None:
        parts.append("method {}".format(candidate["levelset_method"]))
    return " · ".join(str(part) for part in parts if part)


def _polygon_review_payload(review, directory, visible_ids=None):
    reviewed = {}
    for key, check in review.get("candidates", {}).items():
        if visible_ids is not None and key not in visible_ids:
            continue
        frame_rows = []
        for record in check.get("frames", []):
            urls = {side: _relative_url(path, directory) for side, path in record.get("difference_maps", {}).items()}
            frame_rows.append(dict(record, difference_urls=urls))
        reviewed[key] = dict(check, frames=frame_rows)
    payload = dict(review, candidates=reviewed)
    if visible_ids is not None:
        payload["trial_count"] = len(review.get("candidates", {}))
        payload["review_order"] = [key for key in review.get("review_order", []) if key in reviewed]
        payload["eligible"] = [key for key in review.get("eligible", []) if key in reviewed]
        payload["roles"] = {role: key if key in reviewed else None
                            for role, key in review.get("roles", {}).items()}
    if review.get("confirmation_review"):
        payload["confirmation_review"] = _polygon_review_payload(review["confirmation_review"], directory, visible_ids)
    return payload


def _payload(manifest, output_path):
    advice = manifest.get("advice") or {}
    definitions = advice.get("candidates") or []
    runtime = manifest.get("candidates") or []
    runtime_by_id = {str(item["id"]): item for item in runtime}
    latest = (manifest.get("jobs") or [{}])[-1]
    job_id = latest.get("id")
    job_ids = set(latest.get("candidate_ids") or [])
    schema = manifest.get("schema_version")
    current_only = schema in (4, 5) and bool(job_id)
    if len(runtime_by_id) != len(runtime):
        raise ValueError("Runtime candidate IDs must be unique")
    candidate_ids = set()
    candidates = []
    all_items = list(definitions) + [item for item in runtime
                                    if not any(str(d.get("id")) == str(item.get("id"))
                                               for d in definitions)]
    manifest_path = Path(manifest.get("manifest_path") or
                         Path(manifest.get("session_directory") or output_path.parent) / "advisor_session.json")
    manifest_path = manifest_path.resolve()
    frames = set()
    for frame in (latest if current_only else manifest).get("frames") or []:
        if not isinstance(frame, int) or isinstance(frame, bool):
            raise ValueError("Report frames must be integers")
        frames.add(frame)
    for definition in all_items:
        candidate_id = str(definition["id"])
        if not candidate_id or candidate_id in candidate_ids:
            raise ValueError("Report candidate IDs must be unique and non-empty")
        candidate_ids.add(candidate_id)
        live = runtime_by_id.get(candidate_id, {})
        candidate = dict(definition)
        candidate.update(live)
        tests = []
        result_frames = set()
        for result in live.get("results") or []:
            if current_only and (candidate_id not in job_ids or result.get("job_id") != job_id):
                continue
            result = dict(result)
            frame = result.get("frame")
            if not isinstance(frame, int) or isinstance(frame, bool):
                raise ValueError("Result frames must be integers")
            if frame in result_frames:
                raise ValueError("A candidate cannot have duplicate results for one frame")
            result_frames.add(frame)
            frames.add(frame)
            tests.append({
                "frame": frame,
                "status": result.get("status", "pending"),
                "job_id": result.get("job_id"),
                "cache_bytes": result.get("cache_bytes"),
                "geometry_seconds": result.get("geometry_seconds"),
                "render_seconds": result.get("render_seconds"),
                "geometry": result.get("geometry") or {},
                "peak_ram_bytes": result.get("peak_ram_bytes"),
                "peak_vram_bytes": result.get("peak_vram_bytes"),
                "preview_url": _relative_url(result.get("preview_path"), output_path.parent),
                "image_url": _relative_url(result.get("image_path"), output_path.parent),
                "cache_url": _relative_url(result.get("cache_path"), output_path.parent),
                "preview_transform": result.get("preview_transform"),
                "png_color_space": result.get("png_color_space"),
                "error": result.get("error"),
                "device_notes": result.get("device_notes") or [],
                "material": result.get("material"),
                "render_binding": result.get("render_binding"),
            })
        worker_log = candidate.get("worker_log_path")
        status = candidate.get("status", "planned")
        error = candidate.get("error")
        notes = candidate.get("device_notes") or []
        if current_only:
            current_dir = latest.get("directory")
            log_in_job = bool(worker_log and current_dir and Path(worker_log).resolve().is_relative_to(
                Path(current_dir).resolve()) and candidate_id in job_ids)
            if not log_in_job:
                worker_log = None
            notes = list(dict.fromkeys(n for test in tests for n in test["device_notes"]))
            error = next((test["error"] for test in tests if test["error"]), None)
            if not tests and not log_in_job:
                status = "pending" if candidate_id in job_ids else "outside this job"
            elif tests and not log_in_job:
                outcomes = {test["status"] for test in tests}
                status = next(iter(outcomes)) if len(outcomes) == 1 else "partial"
        candidates.append({
            "id": candidate_id,
            "label": str(candidate.get("label") or candidate_id),
            "reason": str(candidate.get("reason") or ""),
            "trial_source": candidate.get("trial_source"),
            "projected_voxel_pixels": candidate.get("projected_voxel_pixels"),
            "parameters": _parameter_summary(candidate),
            "status": status,
            "error": error,
            "device_notes": notes,
            "worker_log_url": _relative_url(worker_log, output_path.parent),
            "pfs_node_path": candidate.get("pfs_node_path"),
            "historical_measurements": _history(definition),
            "results": tests,
            "command": _python_command(manifest_path, candidate_id),
        })
    selection = manifest.get("selection") or {}
    selected_id = selection.get("candidate_id")
    tradeoffs = advice.get("tradeoffs") or []
    review = latest.get("render_review")
    if schema in (4, 5) and review:
        visible_ids = None
        if schema == 5:
            checks = review.get("candidates", {})
            visible_ids = {key for key, check in checks.items()
                           if check.get("status") in ("pass", "uncertain")}
            candidates = [candidate for candidate in candidates if candidate["id"] in visible_ids]
            recommended = set(review.get("roles", {}).values())
            candidates.sort(key=lambda candidate: (candidate["id"] not in recommended,
                                                    checks[candidate["id"]]["status"] == "uncertain"))
        review = _polygon_review_payload(review, output_path.parent, visible_ids)
    elif schema == 5 and current_only:
        candidates = [candidate for candidate in candidates
                      if candidate["id"] in job_ids and candidate["status"] not in ("failed", "invalid")]
    selectable_ids = {candidate["id"] for candidate in candidates}
    return {
        "session_id": str(manifest.get("session_id") or "Advisor"),
        "schema_version": manifest.get("schema_version"),
        "trial_policy": advice.get("trial_policy") or {},
        "case_weights": advice.get("case_weights") or {},
        "cost_policy": manifest.get("cost_policy") or {},
        "tradeoffs": tradeoffs,
        "recommendation_id": advice.get("recommendation_id"),
        "selected_id": selected_id if selected_id in selectable_ids and (not current_only or selected_id in job_ids) else None,
        "reasons": advice.get("reasons") or [],
        "context": manifest.get("context") or {},
        "render_check_settings": manifest.get("render_check_settings"),
        "render_review": review,
        "review_job_id": latest.get("id"),
        "review_job_status": latest.get("status"),
        "review_job_frames": latest.get("frames") or [],
        "frames": sorted(frames),
        "candidates": candidates,
        "manifest_url": _relative_url(manifest_path, output_path.parent),
    }


def write_report(manifest, output_path=None):
    """Write one self-contained HTML page and return its absolute path.

    Images stay as relative file links rather than being embedded in the page.
    No render, scene modification, browser launch, or manifest change occurs.
    """
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a dictionary")
    if output_path is None:
        directory = manifest.get("session_directory")
        if not directory:
            raise ValueError("session_directory or output_path is required")
        output_path = Path(directory) / "comparison.html"
    output_path = Path(output_path).resolve()
    payload = _payload(manifest, output_path)
    serialized = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    # JSON is data, not executable text. Escape HTML delimiters even inside JSON
    # string values so a label or filesystem path cannot close the script block.
    for old, new in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                     ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        serialized = serialized.replace(old, new)
    document = _HTML.replace("__TITLE__", html.escape(payload["session_id"]))
    document = document.replace("__DATA__", serialized)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output_path.parent,
                                         suffix=".tmp", delete=False) as handle:
            temporary_path = handle.name
            handle.write(document)
        os.replace(temporary_path, output_path)
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    return str(output_path)


_HTML = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Advisor · __TITLE__</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{background:#14181e;color:#e5eaf2;font:15px/1.6 system-ui,sans-serif;margin:0}main{max-width:1550px;margin:auto;padding:26px}h1,h2,h3,p{margin:0 0 12px}h1{font-size:26px}h2{font-size:20px}h3{font-size:17px}section{margin:22px 0}.muted{color:#a9b4c5}.card{background:#1e2530;border:1px solid #394557;border-radius:10px;padding:16px;min-width:0}.badge{display:inline-block;color:#b9f1d1;border:1px solid #478163;border-radius:12px;padding:0 9px;margin-bottom:8px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:14px}.toolbar{display:flex;flex-wrap:wrap;gap:12px;align-items:center}select,button,textarea{font:inherit;background:#263143;color:#f1f4f8;border:1px solid #56657c;border-radius:6px;padding:7px 10px}button{cursor:pointer}textarea{width:100%;min-height:92px;resize:vertical;overflow-wrap:anywhere}a{color:#a0c9ff}table{width:100%;border-collapse:collapse;margin:8px 0 14px}th,td{padding:7px 9px;border-bottom:1px solid #394557;text-align:left;vertical-align:top}th{color:#a9b4c5;font-weight:normal;width:40%}img{width:100%;height:auto;display:block;background:#111;border:1px solid #394557}.empty{min-height:180px;display:grid;place-items:center;background:#171d26;border:1px dashed #47546a;color:#a9b4c5;padding:18px}.error{color:#ffc1b9;white-space:pre-wrap;overflow-wrap:anywhere}.facts{font-size:13px;overflow-wrap:anywhere}details{margin-top:10px}summary{cursor:pointer;color:#bed3ef}.spaced{margin-top:15px}#copy-status{min-height:24px;color:#b9f1d1}noscript{display:block;padding:18px;color:#ffc1b9}
.preview-media{position:relative;display:block}.preview-media img{border:0}.preview-mark{position:absolute;pointer-events:none;border:2px solid #ffcc63;box-shadow:0 0 0 1px #181b23}.focus-mark{border:1px dashed #78e6ee;box-shadow:none}.finding{border-left:3px solid #ffcc63;padding-left:9px;margin:8px 0}.review-status{font-weight:600}.status-flagged,.status-review{color:#ffd27c}.status-clear{color:#a7e8ce}.focus-note{color:#93e4e9}.review-roles th{width:auto}.review-roles thead th{color:#e5eaf2;font-weight:600}.regions-control{display:inline-flex;gap:6px;align-items:center}.regions-control[hidden]{display:none}
@media(max-width:700px){main{padding:12px}.grid{grid-template-columns:minmax(0,1fr)}}
.excluded-mark{border:1px dashed #a6afbb;background:repeating-linear-gradient(135deg,transparent,transparent 5px,#99a4b240 5px,#99a4b240 7px);box-shadow:none}
.decision-table{overflow-x:auto}.decision-table th{width:auto}.decision-table thead th{font-weight:600;color:#e5eaf2}.status-pass{color:#a7e8ce}.status-fail,.status-invalid{color:#ffc1b9}.status-uncertain{color:#ffd27c}
.card.recommended{border-color:#78bf9a;border-top:4px solid #78bf9a}.recommended .badge{background:#244538;color:#d7ffe9}.status-uncertain{font-weight:600}
</style>
<main>
<h1>NB-FLIP Surface Advisor</h1><p class="muted">__TITLE__</p><p id="context" class="muted"></p>
<section id="review-panel" class="card" hidden><h2>Render-checked recommendations</h2><p id="review-summary"></p><div id="review-roles"></div><p id="review-focus" class="facts muted"></p><ul id="review-issues"></ul></section>
<section><h2 id="advice-heading">Recommended settings</h2><p id="recommendation"></p><ul id="basis"></ul><div id="advice" class="grid"></div></section>
<section><div class="toolbar"><h2>Current keyframe results</h2><label>Scene frame <select id="frame"></select></label><label id="regions-control" class="regions-control" hidden><input id="regions" type="checkbox" checked>Show check regions</label></div><p id="scope" class="muted"></p><div id="results" class="grid"></div></section>
<section class="card"><h2>Choose a candidate</h2><p>Copy the command into the Houdini Python Shell to apply your choice.</p><div class="toolbar"><label>Candidate <select id="selection"><option value="">Choose a candidate…</option></select></label><button id="copy" type="button" disabled>Copy selection command</button><a id="manifest-link">Session record</a></div><textarea id="command" readonly aria-label="Houdini selection command"></textarea><p id="copy-status" role="status"></p></section>
<noscript>Open this local page in a browser with JavaScript enabled. The original results are also available in the session record.</noscript>
</main>
<script id="advisor-data" type="application/json">__DATA__</script>
<script>
'use strict';
const data=JSON.parse(document.getElementById('advisor-data').textContent);
const byId=new Map(data.candidates.map(c=>[c.id,c]));
const selector=document.getElementById('selection'),frameSelector=document.getElementById('frame');
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined&&text!==null)n.textContent=String(text);if(cls)n.className=cls;return n;}
function number(value,digits=3){return typeof value==='number'&&Number.isFinite(value)?value.toLocaleString('en-US',{maximumFractionDigits:digits}):'Not measured';}
function seconds(value){return typeof value==='number'&&Number.isFinite(value)?number(value)+' s':'Not measured';}
function bytes(value){if(typeof value!=='number'||!Number.isFinite(value))return 'Not measured';return value>=1048576?number(value/1048576,3)+' MiB':number(value/1024,2)+' KiB';}
function table(rows){const t=el('table');for(const [label,value] of rows){const row=el('tr');row.append(el('th',label),el('td',value));t.append(row);}return t;}
function history(candidate){if(!candidate.historical_measurements.length)return null;const detail=el('details');detail.append(el('summary','Historical measurements'));for(const row of candidate.historical_measurements){const box=el('div');const interval=row.frame_start!==null&&row.frame_start!==undefined?String(row.frame_start)+'–'+String(row.frame_end??row.frame_start):'frame range not recorded';box.append(el('p',(row.scene_id||'Historical record')+' · '+interval+' frames','facts'));const conditions=[];if(row.renderer_engine)conditions.push('Karma '+String(row.renderer_engine).toUpperCase());if(row.particle_separation!==null&&row.particle_separation!==undefined)conditions.push('Particle Separation '+row.particle_separation);if(conditions.length)box.append(el('p',conditions.join(' / '),'facts muted'));box.append(table([['Surface processing',seconds(row.processing_seconds)],['Cache',typeof row.cache_mb_reported==='number'?number(row.cache_mb_reported)+' MB (reported)':'Not measured'],['Rendering',seconds(row.render_seconds)]]));if(row.source)box.append(el('p',typeof row.source==='string'?row.source:JSON.stringify(row.source),'facts muted'));detail.append(box);}return detail;}
const contextFacts=[];if(data.context.renderer_engine)contextFacts.push('Karma '+String(data.context.renderer_engine).toUpperCase());if(data.context.particle_separation!==undefined)contextFacts.push('Particle Separation '+data.context.particle_separation);const settings=data.context.render_settings||{};if(settings.resolutionx&&settings.resolutiony)contextFacts.push(settings.resolutionx+' × '+settings.resolutiony);if(data.context.render_object_path)contextFacts.push('Render object: '+data.context.render_object_path);const mat=data.context.preview_material;if(mat)contextFacts.push('Material: '+(mat.mode==='default'?'Default transparent liquid':mat.path||'Inherited SOP binding'));document.getElementById('context').textContent=contextFacts.join(' / ');
const roleLabels={detail:'Detail priority',cost:'Cost priority',balanced:'Balanced'};
const review=data.render_review;
const version5=data.schema_version===5;
const polygonSearch=version5||data.schema_version===4;
const reviewEnabled=Boolean(polygonSearch||data.render_check_settings||review);
const checkNames={silhouette:'Jagged silhouette',stripes:'Repeated light and dark stripes'};
const checkStates={clear:'No excess signal in the two comparative checks',review:'Needs visual review',flagged:'Repeated local differences flagged',unavailable:'Insufficient evidence',pass:'Pass',fail:'Fail',uncertain:'Uncertain',invalid:'Invalid comparison'};
const trialLabels={requested:'User request',fine_reference:'Fine reference',coarse_reference:'Coarse reference',historical_start:'Historical starting point',historical_tradeoff:'Historical trade-off',exploration:'New configuration',adaptive:'Follow-up trial'};
function candidateLabel(id){return byId.get(id)?.label||id||'Unavailable';}
function tierLabel(tier){
    if(tier===2)return 'No localized loss detected within the checks';
    if(tier===1)return 'Visible differences within acceptance limits';
    return 'Undetermined';
}
function comparisonTable(titles,rows){
    const wrap=el('div',null,'decision-table'),t=el('table'),head=el('thead'),header=el('tr');
    for(const label of titles)header.append(el('th',label));
    head.append(header);t.append(head);
    const body=el('tbody');
    for(const values of rows){
        const row=el('tr');for(const value of values)row.append(el('td',value));body.append(row);
    }
    t.append(body);wrap.append(t);return wrap;
}
function polygonReview(){
    document.querySelector('main h1').textContent='NB-FLIP Polygon Advisor';
    document.getElementById('advice-heading').textContent='Preview trial plan';
    document.getElementById('review-panel').hidden=false;
    const summary=document.getElementById('review-summary'),box=document.getElementById('review-roles');
    const policy=review?.cost_policy||data.cost_policy,plan=data.trial_policy;
    const horizon=policy.target_frame_count;
    const accounting=horizon?'Frame count for cost limits: '+horizon+'.':'Cost limits use the sampled frames.';
    const limits=[];
    if(version5&&policy.max_total_seconds!=null)limits.push('Total time cap '+seconds(policy.max_total_seconds));
    if(!version5&&policy.max_render_seconds!=null)limits.push('Render cap '+seconds(policy.max_render_seconds));
    if(policy.max_cache_mb!=null)limits.push('Cache cap '+number(policy.max_cache_mb)+' MB');
    if(limits.length===0)limits.push('No hard time or storage limit');
    const timeName=version5?'total time (processing + rendering)':'render time';
    const timeExtra=version5?policy.balanced_time_extra:policy.balanced_render_extra;
    const rule='Time tie: '+seconds(policy.time_tie_seconds??0)+'. Balanced allows '+number(100*(timeExtra??0.15))+'% additional '+timeName+' and '+number(100*(policy.balanced_cache_extra??0.15))+'% additional cache over Cost.';
    box.append(el('p',accounting+' '+limits.join(' / ')+'. '+rule,'facts muted'));
    const fine=review?review.fine_reference:plan.fine_reference,coarse=review?review.coarse_reference:plan.coarse_reference;
    if(!version5||!review||byId.has(fine)){
        const references='Fine reference: '+candidateLabel(fine)+(version5?'':' / Coarse reference: '+candidateLabel(coarse));
        box.append(el('p',references+'. '+(plan.reference_note||''),'facts muted'));
    }
    const weights=Object.entries(data.case_weights||{});
    if(weights.length){
        const detail=el('details');
        detail.append(el('summary','Historical shot weights for trial generation'),
            el('p',weights.map(([id,w])=>id+' '+number(w)).join(' / '),'facts'));
        box.append(detail);
    }
    if(!review){
        summary.textContent=version5&&data.review_job_status==='failed'?'Preview job failed. See the session record for diagnostics.':data.review_job_id?'Waiting for comparable results from the latest preview job.':'Run the trial plan to measure this shot and select roles.';
        return;
    }
    const checks=review.candidates||{},ids=Object.keys(checks),passed=ids.filter(id=>checks[id].status==='pass');
    const frameText=(review.frames||data.review_job_frames).join(', ');
    const total=review.trial_count??ids.length;
    summary.textContent=passed.length+' of '+total+' trials passed the visual checks. '+(review.eligible||[]).length+' qualify for measured role selection. Preview frames: '+frameText+'.';
    if(version5&&total>ids.length)summary.append(document.createTextNode(' '+(total-ids.length)+' failed or invalid trial(s) omitted.'));
    if(version5&&!ids.length){
        summary.append(document.createTextNode(' No passing or uncertain configurations to display. See the session record for trial diagnostics.'));
        for(const issue of review.issues||[])document.getElementById('review-issues').append(el('li',issue));
        return;
    }
    if(ids.some(id=>checks[id].cost?.projected))box.append(el('p','Delivery figures below estimate the sampled mean per frame multiplied by the target frame count. Full-sequence time and cache can differ.','facts muted'));
    if(review.confirmation_review)box.append(el('p','Additional paired visual check: frame '+review.confirmation_review.frames.join(', ')+'. Role costs use only the common primary frames.','facts muted'));
    else if((review.frames||[]).length===1)box.append(el('p','Only one frame was checked. Temporal stability is undetermined.','facts muted'));
    const rows=version5?[...new Set(Object.values(review.roles||{}).filter(Boolean))].map(id=>{
        const chosen=Object.keys(roleLabels).filter(role=>review.roles[role]===id);
        const cost=checks[id]?.cost;
        return [checkedRoles(id),candidateLabel(id),seconds(cost?.total_seconds),cost?number(cost.cache_mb)+' MB':'—',
                chosen.map(role=>roleLabels[role]+': '+(review.role_reasons?.[role]||'')).join(' / ')];
    }):['cost','detail','balanced'].map(role=>{
        const id=review.roles?.[role],cost=checks[id]?.cost;
        return [roleLabels[role],id?candidateLabel(id):'Withheld',cost?seconds(cost.render_seconds):'—',
                cost?number(cost.cache_mb)+' MB':'—',review.role_reasons?.[role]||'Awaiting measurements'];
    });
    if(rows.length)box.append(comparisonTable(['Role','Configuration',version5?'Total time':'Render time','Cache','Decision'],rows));
    else box.append(el('p','No role assigned. See the eligibility reasons below.','facts'));
    const ledger=el('details');ledger.append(el('summary',version5?'Eligibility and costs for displayed trials':'Eligibility and costs for every trial'));
    const ledgerHead=['Trial','Visual check','Visual tier',...(version5?['Total time']:[]),'Rendering','Cache',version5?'Processing':'Measured processing','Eligibility'];
    ledger.append(comparisonTable(ledgerHead,ids.map(id=>{
        const check=checks[id],cost=check.cost;
        return [candidateLabel(id),checkStates[check.status]||'Undetermined',tierLabel(check.visual_tier),
                ...(version5?[seconds(cost?.total_seconds)]:[]),seconds(cost?.render_seconds),cost?number(cost.cache_mb)+' MB':'Not measured',
                seconds(cost?.geometry_seconds),check.exclusion_reason||((review.eligible||[]).includes(id)?'Eligible':'Unconfirmed')];
    })));
    box.append(ledger);
    if(review.review_order?.length)box.append(el('p','Inspect first: '+review.review_order.map(candidateLabel).join(' / '),'facts'));
    const findings=document.getElementById('review-issues');
    for(const issue of review.issues||[])findings.append(el('li',issue));
    for(const item of review.shared_findings||[])findings.append(el('li','Shared across trials / frame '+item.frame+' / '+(version5?item.kind:(item.evidence||item.kind))));
    document.getElementById('review-focus').textContent=version5?'Check the marked regions at shot size. Each trial shows its fine-reference SSIM and local visual findings.':'Inspect the marked regions at their original size. Similarity metrics indicate where to look. Local findings and trial validity determine eligibility.';
    document.getElementById('regions-control').hidden=false;
}
function checkedRoles(id){
    return Object.keys(roleLabels).filter(role=>review?.roles?.[role]===id).map(role=>roleLabels[role]).join(' · ');
}
function showReview(){
    if(!reviewEnabled)return;
    if(polygonSearch){polygonReview();return;}
    document.getElementById('advice-heading').textContent='Proposed settings before rendering';
    document.getElementById('review-panel').hidden=false;
    const focus=review?.focus_region??data.render_check_settings?.focus_region;
    const areaNote=focus?' The cyan outline marks your optional focus region.':'';
    document.getElementById('review-focus').textContent='The checks scan the full frame for jagged edges and repeated stripes. Fine highlights and real surface detail can also trigger them.'+areaNote;
    const summary=document.getElementById('review-summary');
    if(!review){
        const active=['queued','starting','running'].includes(data.review_job_status);
        summary.textContent=active?'Preview running. Checked roles will appear when this job finishes.':
            data.review_job_id?'The latest preview job has no completed image review.':'Run a keyframe preview to check the proposed settings on this shot.';
        return;
    }
    const chosen=Object.values(review.roles||{}).filter(Boolean);
    const tested=(review.frames||data.review_job_frames).join(', ');
    const scope=tested?' Frames '+tested+'.':'';
    summary.textContent=(chosen.length?'Checked roles use the available previews and their measured costs.':
        'No checked recommendation is available. Inspect the preview evidence below.')+scope;
    if(chosen.length)summary.append(document.createTextNode(' Detail and balanced retain their proposed setting only if both checks clear it. Cost uses eligible clips with comparable timings.'));
    if(review.status==='partial')summary.append(document.createTextNode(' Some checks are incomplete.'));
    if(Number.isFinite(review.image_check_seconds))summary.append(document.createTextNode(' Image checks took '+seconds(review.image_check_seconds)+' across these previews.'));
    const grid=el('table',null,'review-roles');
    const headings=el('tr'); for(const label of ['Priority','Before rendering','After preview'])headings.append(el('th',label));
    const head=el('thead');head.append(headings);grid.append(head);
    for(const [role,label] of Object.entries(roleLabels)){
        const row=el('tr');
        const original=data.tradeoffs.find(item=>item.role===role)?.candidate_id;
        const revised=review.roles?.[role];
        row.append(el('th',label),el('td',byId.get(original)?.label||'—'),el('td',byId.get(revised)?.label||'Withheld'));
        grid.append(row);
    }
    document.getElementById('review-roles').append(grid);
    for(const issue of review.issues||[])document.getElementById('review-issues').append(el('li',issue));
    document.getElementById('regions-control').hidden=false;
}
showReview();
function candidateRoles(candidate){
    return data.tradeoffs.filter(role=>role.candidate_id===candidate.id);
}
function roleSummary(roles){
    return roles.map(role=>roleLabels[role.role]||role.role).join(' · ');
}
function costLeaders(leaderByCase){
    const entries=Object.entries(leaderByCase||{});
    if(!entries.length)return null;
    const detail=el('details');
    detail.append(el('summary','Historical cases with different time and storage leaders'));
    for(const [caseId,leaders] of entries){
        detail.append(el('h3',caseId),table([
            ['Fastest processing + rendering',leaders.fastest+' · '+seconds(leaders.fastest_seconds)],
            ['Smallest .bgeo.sc cache',leaders.smallest+' · '+number(leaders.smallest_mb)+' MB (reported)']
        ]));
    }
    return detail;
}
const recommended=byId.get(data.recommendation_id);
const recommendation=document.getElementById('recommendation');
if(recommended)recommendation.textContent='Suggested setting: '+recommended.label;
else recommendation.hidden=true;
for(const reason of data.reasons)document.getElementById('basis').append(el('li',reason));
for(const candidate of data.candidates){
    const roles=candidateRoles(candidate);
    const summary=roleSummary(roles);
    const selectionRoles=reviewEnabled?checkedRoles(candidate.id):summary;
    const prefix=selectionRoles||(version5&&review?checkStates[review.candidates[candidate.id]?.status]:'');
    const option=el('option',prefix?prefix+' — '+candidate.label:candidate.label);
    option.value=candidate.id;
    selector.append(option);
    if(version5&&review)continue;
    const card=el('article',null,'card');
    if(summary)card.append(el('span',summary,'badge'));
    else if(candidate.id===data.recommendation_id)card.append(el('span','Suggested setting','badge'));
    card.append(el('h3',candidate.label),el('p',candidate.parameters,'facts'));
    if(roles.length){
        for(const role of roles){
            const explanation=el('p');
            if(roles.length>1)explanation.append(el('strong',(roleLabels[role.role]||role.role)+' · '));
            explanation.append(document.createTextNode(role.reason));
            card.append(explanation);
            const leaders=costLeaders(role.historical_split_cost_leaders);
            if(leaders)card.append(leaders);
        }
    }
    if(polygonSearch&&candidate.trial_source)card.append(el('p',trialLabels[candidate.trial_source]||candidate.trial_source,'facts muted'));
    if(polygonSearch&&candidate.projected_voxel_pixels!=null)card.append(el('p','Estimated voxel at the sampled depth: '+number(candidate.projected_voxel_pixels,2)+' px','facts muted'));
    if(candidate.reason)card.append(el('p',candidate.reason));
    const prior=history(candidate);
    if(prior&&polygonSearch){
        for(const row of candidate.historical_measurements){
            if(!row.visual_source)continue;
            const verdict=row.accepted===true?'Accepted':row.accepted===false?'Rejected':'Ungraded';
            prior.append(el('p',row.scene_id+' / '+verdict+' / '+row.visual_source,'facts muted'));
        }
    }
    if(prior)card.append(prior);
    document.getElementById('advice').append(card);
}
if(version5&&review){
    document.getElementById('advice-heading').closest('section').hidden=true;
}else if(polygonSearch&&review){
    const trials=document.getElementById('advice'),details=el('details');
    trials.replaceWith(details);
    details.append(el('summary','Show all proposed settings and their historical evidence'),trials);
}
if(data.selected_id)selector.value=data.selected_id;
function selectionChanged(){
    const command=byId.get(selector.value)?.command||'';
    document.getElementById('command').value=command;
    document.getElementById('copy').disabled=!command;
    document.getElementById('copy-status').textContent='';
}
selector.addEventListener('change',selectionChanged);selectionChanged();
const manifestLink=document.getElementById('manifest-link');if(data.manifest_url)manifestLink.href=data.manifest_url;else manifestLink.hidden=true;
if(version5&&!data.candidates.length){
    document.getElementById('results').closest('section').hidden=true;
    selector.closest('section').hidden=true;
    document.getElementById('advice-heading').closest('section').hidden=true;
    if(data.manifest_url)document.getElementById('review-panel').append(manifestLink);
}
for(const frame of data.frames){const option=el('option',frame);option.value=frame;frameSelector.append(option);}
frameSelector.disabled=!data.frames.length;
document.getElementById('scope').textContent=data.frames.length?'Preview frames: '+data.frames.join(', ')+'. Time and storage values cover the selected frame.':'Candidates are ready. Run an optional keyframe test to show images and measured costs here.';
function addBox(link,coords,kind){
    if(!Array.isArray(coords)||coords.length!==4||!coords.every(Number.isFinite))return;
    const [x,y,right,bottom]=coords;
    if(x<0||y<0||right>1||bottom>1||right<=x||bottom<=y)return;
    const mark=el('span',null,'preview-mark '+({focus:'focus-mark',excluded:'excluded-mark'}[kind]||''));
    mark.setAttribute('aria-hidden','true');
    Object.assign(mark.style,{left:(100*x)+'%',top:(100*y)+'%',width:(100*(right-x))+'%',height:(100*(bottom-y))+'%'});
    link.append(mark);
}
function addPreview(card,candidate,result,details,frameFindings){
    if(!result.preview_url){
        card.append(el('div',result.status==='complete'?'No preview image for this frame':'No preview image available yet','empty'));
        return;
    }
    const link=el('a',null,'preview-media');
    link.href=result.preview_url;link.target='_blank';link.rel='noopener';
    const image=el('img');
    image.src=result.preview_url;image.alt=candidate.label+', frame '+result.frame;
    image.addEventListener('error',()=>link.replaceWith(el('div','Preview image not found. Open the original image or session record.','empty')));
    link.append(image);
    if(review&&result.job_id===data.review_job_id&&document.getElementById('regions').checked){
        addBox(link,review.focus_region??data.render_check_settings?.focus_region,'focus');
        addBox(link,details?.exclude_region,'excluded');
        if(details?.width>0&&details?.height>0){
            for(const item of frameFindings){
                if(!Array.isArray(item.bbox))continue;
                const [x,y,right,bottom]=item.bbox;
                addBox(link,[x/details.width,y/details.height,right/details.width,bottom/details.height],'finding');
            }
        }
    }
    card.append(link);
}
function addCheckEvidence(card,check,findings,frame){
    if(!check)return;
    const frames=check.frames||[];
    if(polygonSearch){
        if(check.visual_tier!=null)card.append(el('p',tierLabel(check.visual_tier),'facts'));
        if(version5&&check.decision_reason)card.append(el('p',check.decision_reason,'facts'));
        if(check.exclusion_reason)card.append(el('p',check.exclusion_reason,'facts muted'));
        const sample=frames.find(item=>item.frame===frame);
        const rows=[];
        if(version5){
            const fine=sample?.metrics?.fine;
            if(fine)rows.push(['Fine / common area',number(fine.ssim,4)]);
            if(fine?.focus)rows.push(['Fine / focus',number(fine.focus.ssim,4)]);
            if(rows.length)card.append(comparisonTable(['Frame '+frame+' vs reference','SSIM'],rows));
        }else{
            for(const [name,values] of Object.entries(sample?.metrics||{})){
                const side=name==='fine'?'Fine':'Coarse';
                rows.push([side+' / common area',number(values.ssim,4),number(values.mae,2)]);
                if(values.focus)rows.push([side+' / focus',number(values.focus.ssim,4),number(values.focus.mae,2)]);
            }
            if(rows.length)card.append(comparisonTable(['Frame '+frame+' vs reference','SSIM','MAE (0–255)'],rows));
        }
        if(sample?.mask_source)card.append(el('p','Footprint source: '+sample.mask_source,'facts muted'));
        const urls=Object.entries(sample?.difference_urls||{});
        if(urls.length){
            const maps=el('p',null,'facts');
            for(const [side,url] of urls){
                if(!url||(version5&&side!=='fine'))continue;
                const a=el('a','Difference map / '+side);a.href=url;a.target='_blank';a.rel='noopener';
                maps.append(a,document.createTextNode('  '));
            }
            card.append(maps,el('p',version5?'Brighter pixels show lower local SSIM against the fine reference.':'Red amplifies RGB error (4×). Blue shows local luminance dissimilarity.','facts muted'));
        }
        if(check.temporal_note)card.append(el('p',check.temporal_note,'facts muted'));
    }else if(frames.length){
        const counts=[];
        for(const [kind,label] of Object.entries(checkNames)){
            const found=new Set((check.findings||[]).filter(item=>item.kind===kind).map(item=>item.frame));
            const sampled=frames.filter(item=>item.measured?.[kind]).length;
            counts.push(sampled?label+' on '+found.size+' of '+sampled+' sampled frames':label+' · no usable frames');
        }
        card.append(el('p',counts.join(' · '),'facts muted'));
        if(frames.find(item=>item.frame===frame)?.exclude_region)card.append(el('p','Hatched region: known overlay. Overlapping check windows were skipped.','facts muted'));
    }
    for(const item of findings){
        const finding=el('div',null,'finding');
        const label=checkNames[item.kind]||String(item.kind).replace(/_/g,' ');
        const location=Array.isArray(item.bbox)?' · ['+item.bbox.join(', ')+') px':'';
        finding.append(el('strong',label+location));
        if(item.evidence)finding.append(el('p',item.evidence));
        const statistics=[];
        if(item.in_focus)statistics.push('Overlaps focus region');
        const peers=(item.peer_candidates||[]).filter(id=>!version5||byId.has(id));
        if(peers.length)statistics.push('Compared with '+peers.map(candidateLabel).join(', '));
        const supporting=item.supporting_frames||item.frames;
        if(supporting?.length)statistics.push('Supporting frames '+supporting.join(', '));
        if(statistics.length)finding.append(el('p',statistics.join(' · '),'facts muted'));
        card.append(finding);
    }
    const otherFrames=[...new Set((check.findings||[]).map(item=>item.frame))].filter(n=>n!==frame&&data.frames.includes(n)).sort((a,b)=>a-b);
    if(otherFrames.length){
        const navigate=el('div',null,'toolbar');
        navigate.append(el('span','Inspect other frames','facts muted'));
        for(const value of otherFrames){
            const button=el('button',value);button.type='button';
            button.addEventListener('click',()=>{frameSelector.value=value;showFrame();});
            navigate.append(button);
        }
        card.append(navigate);
    }
    for(const issue of check.issues||[])card.append(el('p',issue,'facts muted'));
}
function showFrame(){
    const frame=Number(frameSelector.value),box=document.getElementById('results');
    box.replaceChildren();
    for(const candidate of data.candidates){
        const card=el('article',null,'card');
        box.append(card);
        const summary=reviewEnabled?checkedRoles(candidate.id):roleSummary(candidateRoles(candidate));
        if(summary){
            if(version5)card.classList.add('recommended');
            card.append(el('span',version5?'Recommended · '+summary:summary,'badge'));
        }
        card.append(el('h3',candidate.label),el('p',candidate.parameters,'facts'));
        const result=candidate.results.find(r=>r.frame===frame);
        const confirmation=review?.confirmation_review;
        const check=confirmation?.frames?.includes(frame)?confirmation.candidates?.[candidate.id]:review?.candidates?.[candidate.id];
        if(review){
            const state=checkStates[check?.status]||'Not checked in the latest job';
            card.append(el('p',state,'review-status status-'+(check?.status||'unavailable')));
        }
        if(version5&&review){
            const details=el('details');
            details.append(el('summary','Trial settings and historical evidence'));
            if(candidate.trial_source)details.append(el('p',trialLabels[candidate.trial_source]||candidate.trial_source,'facts'));
            if(candidate.reason)details.append(el('p',candidate.reason,'facts'));
            const prior=history(candidate);
            if(prior)details.append(prior);
            card.append(details);
        }
        const deviceNotes=new Set([...(candidate.device_notes||[]),...(result?.device_notes||[])]);
        for(const note of deviceNotes)card.append(el('p',note,'error'));
        if(candidate.worker_log_url){
            const log=el('a','Worker log','facts');log.href=candidate.worker_log_url;card.append(log);
        }
        if(!result){
            card.append(el('div',candidate.status==='outside this job'?'Outside this preview job':data.frames.length?'Not tested at this frame':'Not tested','empty'));
            if(candidate.status==='failed')card.append(el('p',candidate.error||'Candidate preparation failed','error'));
            addCheckEvidence(card,check,[],frame);
            continue;
        }
        const currentJob=result.job_id===data.review_job_id;
        const frameFindings=currentJob?(check?.findings||[]).filter(item=>item.frame===frame):[];
        const info=(check?.frames||[]).find(item=>item.frame===frame);
        const status={complete:'Complete',failed:'Failed',running:'Running'}[result.status]||'Pending';
        card.append(el('p','Frame '+result.frame+' · '+status,'muted'));
        if(reviewEnabled&&data.review_job_id&&!currentJob)card.append(el('p','Image from an earlier preview job.','facts muted'));
        addPreview(card,candidate,result,info,frameFindings);
        addCheckEvidence(card,check,frameFindings,frame);
        if(result.material)card.append(el('p','Material: '+(result.material.path||'Inherited SOP binding')+' ('+result.material.mode+')','facts muted'));
        const g=result.geometry||{};
        const completeTime=Number.isFinite(result.geometry_seconds)&&Number.isFinite(result.render_seconds);
        card.append(table([
            ...(version5?[['Total time (processing + rendering)',seconds(completeTime?result.geometry_seconds+result.render_seconds:null)]]:[]),
            ['Surface processing',seconds(result.geometry_seconds)],['Cache file',bytes(result.cache_bytes)],
            ['Rendering',seconds(result.render_seconds)],['Primitives',number(g.primitive_count??g.primitives)],
            ['Points',number(g.point_count??g.points)],['Active voxels',number(g.active_voxels??g.active_voxel_count)],
            ['Peak RAM / VRAM',bytes(result.peak_ram_bytes)+' / '+bytes(result.peak_vram_bytes)]
        ]));
        const files=el('p',null,'facts');
        for(const [label,url] of [['Original render',result.image_url],['Geometry cache',result.cache_url]]){
            if(!url)continue;
            const link=el('a',label);link.href=url;files.append(link,document.createTextNode('  '));
        }
        card.append(files);
        const transform=result.preview_transform||result.png_color_space;
        if(transform)card.append(el('p','Preview transform: '+(typeof transform==='string'?transform:JSON.stringify(transform)),'facts muted'));
        if(result.error)card.append(el('p',result.error,'error'));
    }
}
document.getElementById('regions').addEventListener('change',showFrame);
frameSelector.addEventListener('change',showFrame);showFrame();
document.getElementById('copy').addEventListener('click',async()=>{const command=document.getElementById('command');if(!command.value)return;let copied=false;try{if(navigator.clipboard&&navigator.clipboard.writeText){await navigator.clipboard.writeText(command.value);copied=true;}}catch(error){}if(!copied){command.focus();command.select();try{copied=document.execCommand('copy');}catch(error){}}document.getElementById('copy-status').textContent=copied?'Copied. Run it in the Houdini Python Shell.':'Select the command above and copy it manually.';});
</script></html>
"""
