"""Screen measured Polygon previews in display pixels, within one matched render job."""
from pathlib import Path
import runpy


_checks = runpy.run_path(str(Path(__file__).resolve().parents[1] / "surface_image_checks.py"))
_trusted = _checks["TRUSTED_MASKS"]


def _empty():
    return {"status": "uncertain", "visual_tier": None, "metrics": {}, "frames": [],
            "findings": [], "issues": [], "temporal_note": "Temporal stability was not measured."}


def _rect(region, w, h):
    return (int(region[0]*w), int(region[1]*h),
            min(w, int(region[2]*w + .999)), min(h, int(region[3]*h + .999)))


def _box_mean(values, np, radius=3):
    # Reflected 7x7 windows with integral sums; also works in hython without SciPy.
    n = radius * 2 + 1
    padded = np.pad(values, radius, mode="reflect")
    sums = np.pad(padded, ((1, 0), (1, 0))).cumsum(0, dtype="float64").cumsum(1)
    return ((sums[n:, n:] - sums[:-n, n:] - sums[n:, :-n] + sums[:-n, :-n]) / n**2).astype("float32")


def _ssim_fields(gray, np):
    mean = _box_mean(gray, np)
    return mean, np.maximum(0, _box_mean(gray*gray, np) - mean*mean)


def _compare(a, b, field, focus, np, map_path=None):
    """Use a common union of screen-space liquid footprints and the same excluded overlay."""
    if a is b:
        return {"ssim": 1.0, "mae": 0.0, "focus": {"ssim": 1.0, "mae": 0.0}
                if focus and field[focus[1]:focus[3], focus[0]:focus[2]].any() else None}, None
    am, av = a["ssim_fields"]
    bm, bv = b["ssim_fields"]
    cov = _box_mean(a["gray"] * b["gray"], np) - am*bm
    ssim = ((2*am*bm + 6.5025) / (am*am + bm*bm + 6.5025)
            * (2*cov + 58.5225) / (av + bv + 58.5225)).clip(-1, 1)
    rgb_delta = np.abs(a["rgb"].astype("int16") - b["rgb"]).mean(axis=2, dtype="float32")
    if map_path:
        from PIL import Image
        # Encode both local measurements at the original screen coordinates. Red
        # is display-RGB MAE x4; blue is luminance structure difference (1-SSIM).
        overlay = np.zeros((*field.shape, 3), dtype="uint8")
        overlay[..., 0][field] = np.minimum(255, 4*rgb_delta[field]).astype("uint8")
        overlay[..., 2][field] = (255*np.clip(1-ssim[field], 0, 1)).astype("uint8")
        Image.fromarray(overlay).save(map_path)

    def average(m, d, pixels):
        return {"ssim": round(float(m[pixels].mean()), 6),
                "mae": round(float(d[pixels].mean()), 5)} if pixels.any() else None

    metric = average(ssim, rgb_delta, field)
    metric["focus"] = None
    if focus:
        l, t, r, bot = focus
        region = (slice(t, bot), slice(l, r))
        metric["focus"] = average(ssim[region], rgb_delta[region], field[region])
    # Store local differences on the same tiles as the artifact checks. These
    # patch values locate changes; their magnitude alone cannot disqualify a mesh.
    peak = None
    tile = a["tile"]
    for y in a["ys"]:
        for x in a["xs"]:
            region = (slice(y, y+tile), slice(x, x+tile))
            pix = field[region]
            if pix.sum() < tile:
                continue
            local = average(ssim[region], rgb_delta[region], pix)
            if peak is None or local["mae"] > peak["mae"]:
                peak = dict(local, bbox=[x, y, x+tile, y+tile])
    return metric, peak


def _components(mask, np, labels=False):
    """Eight-connected scanline components, for detached outlines and enclosed holes."""
    parents, stats, previous = [], [], []

    def root(i):
        while i != parents[i]:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for y, row in enumerate(mask):
        ends = np.flatnonzero(np.diff(np.r_[False, row, False])).reshape(-1, 2)
        current = []
        first = 0
        for left, right in ends.tolist():
            while first < len(previous) and previous[first][1] < left:
                first += 1
            active = []
            for j in range(first, len(previous)):
                old_l, _, idx = previous[j]
                if old_l > right:
                    break
                active.append(root(idx))
            if active:
                key = active[0]
                for other in active[1:]:
                    parents[root(other)] = key
            else:
                key = len(parents)
                parents.append(key)
            current.append((left, right, key))
            stats.append((left, right, y, key))
        previous = current
    output = {}
    label_image = np.zeros(mask.shape, "int32") if labels else None
    for left, right, y, i in stats:
        key = root(i)
        if key not in output:
            output[key] = [0, left, y, right, y+1]
        item = output[key]
        item[0] += right-left
        item[1] = min(item[1], left)
        item[3] = max(item[3], right)
        item[4] = y+1
        if labels:
            label_image[y, left:right] = key+1
    if labels:
        return label_image, {idx+1: c for idx, c in output.items()}
    return output.values()


def _visible_features(item, allowed, np):
    """Retain closed, resolved screen features with visible beauty-image contrast."""
    mask, rgb = item["mask"], item["rgb"]
    h, w = mask.shape
    features = []
    item["component_map"], item["components"] = _components(mask, np, labels=True)
    for kind, pixels in (("detached_region", mask), ("opening", ~mask)):
        regions = item["components"].values() if kind == "detached_region" else _components(pixels, np)
        for area, x, y, r, b in regions:
            if area < 9 or x < 2 or y < 2 or r+2 > w or b+2 > h:
                continue
            region = (slice(y-2, b+2), slice(x-2, r+2))
            if not allowed[region].all():
                continue
            local = pixels[region]
            if local.all() or (r-x)*(b-y) > 6*area:
                continue
            inside, outside = rgb[region][local], rgb[region][~local]
            contrast = np.abs(inside.mean(axis=0) - outside.mean(axis=0)).max()
            if contrast >= 12:
                features.append((kind, area, [x, y, r, b]))
    return features


def _feature_findings(ref, item, frame, focus, np):
    results = []
    for kind, area, box in ref["features"]:
        x, y, r, b = box
        nearby = item["mask"][y-2:b+2, x-2:r+2]
        if (nearby.any() if kind == "detached_region" else not nearby.all()):
            continue
        in_focus = _checks["_overlaps_focus"](box, item["size"], focus)
        resolved = area >= (12 if in_focus else 25) and min(r-x, b-y) >= 3
        results.append({"kind": kind, "frame": frame, "bbox": box, "in_focus": in_focus,
                        "severity": "loss" if resolved else "minor", "area_pixels": area,
                        "evidence": f"The fine reference shows a contrasting {area}-pixel "
                        f"{'detached region' if kind == 'detached_region' else 'opening'} here. "
                        "The matched matte has no counterpart within two pixels."})
    return sorted(results, key=lambda f: (f["severity"] == "loss", f["in_focus"], f["area_pixels"]),
                  reverse=True)[:8]


def _boundary_changes(ref, item, valid, np):
    """Find coherent contour retreats outside a two-pixel buffer, allowing small displacements."""
    from PIL import Image, ImageFilter
    mask = item["mask"]
    inflated = np.asarray(Image.fromarray(mask).convert("L").filter(ImageFilter.MaxFilter(5))) > 0
    missing = ref["mask"] & ~inflated & valid
    if missing.sum() < 12:
        return []
    # This includes truncated narrow connections. A difference inside the same
    # projected footprint offers no evidence of true three-dimensional breakage.
    return sorted((c for c in _components(missing, np) if c[0] >= 12),
                  key=lambda c: c[0], reverse=True)


def _split_connection(ref, item, allowed, frame, focus, np):
    """Locate two substantial projected pieces that belonged to one reference region."""
    labels, stats = item["component_map"], item["components"]
    old = ref["component_map"]
    common = (old > 0) & (labels > 0) & allowed
    if len(stats) < 2 or not common.any():
        return None
    stride = max(stats) + 1
    pair, pixels = np.unique(old[common].astype("int64")*stride + labels[common], return_counts=True)
    matches = {}
    for code, count in zip(pair.tolist(), pixels.tolist()):
        source, target = divmod(code, stride)
        if count >= 25 and count >= .75*stats[target][0]:
            matches.setdefault(source, []).append((count, target))
    for source, pieces in matches.items():
        if len(pieces) < 2:
            continue
        for _, target in sorted(pieces, reverse=True)[1:]:
            _, x, y, r, b = stats[target]
            h, w = allowed.shape
            pad = 4
            l, t, right, bottom = max(0,x-pad), max(0,y-pad), min(w,r+pad), min(h,b+pad)
            region = (slice(t,bottom),slice(l,right))
            if not allowed[region].all():
                continue
            # Locate the actual short gap. A new piece with no nearby neighbor
            # could instead be a moving droplet passing through this projection.
            from PIL import Image, ImageFilter
            def expanded(m):
                return np.asarray(Image.fromarray(m).convert("L").filter(ImageFilter.MaxFilter(2*pad+1))) > 0
            own = labels[region] == target
            peer = (labels[region] != 0) & ~own & (old[region] == source)
            gap = expanded(own) & expanded(peer) & ~item["mask"][region] & (old[region] == source)
            if gap.sum() < 6:
                continue
            dy, dx = np.where(gap)
            box = [int(l+dx.min()), int(t+dy.min()), int(l+dx.max()+1), int(t+dy.max()+1)]
            contrast = np.abs(ref["rgb"][region].astype("int16") - item["rgb"][region])[gap].mean()
            if contrast >= 12:
                return {"kind":"connection", "frame":frame, "bbox":box, "severity":"review",
                        "in_focus": _checks["_overlaps_focus"](box, item["size"], focus),
                        "evidence":"One connected matte region in the fine reference separates into two "
                                   "visible pieces here. Inspect the projected gap at shot size."}
    return None


def _read_item(result, settings, np, Image, ImageFilter):
    paths = dict(result, use_alpha=(result.get("liquid_only_alpha", False)
                       or (settings.get("liquid_only_alpha", False) and not result.get("alpha_note"))))
    paths["exclude_region"] = _checks["validate_focus_region"](result.get("exclude_region"))
    gray, mask, origin, issues = _checks["_load_image"](paths, np, Image, ImageFilter)
    with Image.open(paths["preview_path"]) as source:
        rgb = np.asarray(source.convert("RGB"))
    scores, xs, ys, tile, ledges, edges = _checks["_measure"](gray, mask, np, paths["exclude_region"])
    return dict(gray=gray, rgb=rgb, mask=mask, origin=origin, issues=issues, scores=scores, xs=xs, ys=ys,
                tile=tile, ledges=ledges, edges=edges, size=(gray.shape[1], gray.shape[0]),
                exclude_region=paths["exclude_region"], ssim_fields=_ssim_fields(gray, np))


def _shared(items, frame, focus, np):
    if len(items) < 2:
        return []
    first = next(iter(items.values()))
    shared = []
    for kind, (threshold, *_) in _checks["CHECKS"].items():
        support = {}
        for cid, item in items.items():
            if item["origin"] in _trusted:
                present = item["scores"][kind] >= threshold
                support[cid] = present & (item["ledges"] != 0) if kind == "silhouette" else present
        if len(support) < 2:
            continue
        counts = np.sum(list(support.values()), axis=0)
        row, col = np.unravel_index(counts.argmax(), counts.shape)
        if counts[row, col] < 2:
            continue
        x, y, tile = first["xs"][col], first["ys"][row], first["tile"]
        box = [x, y, x+tile, y+tile]
        participants = [cid for cid, present in support.items() if present[row, col]]
        shared.append({"kind": kind, "frame": frame, "bbox": box,
                       "candidate_ids": participants,
                       "in_focus": _checks["_overlaps_focus"](box, first["size"], focus),
                       "evidence": f"{', '.join(participants)} show {kind} signal in this patch. "
                                   "Check the shared shot setup before attributing it to a configuration."})
    return shared


def _artifact_findings(item, others, frame, focus, np):
    output = []
    for kind in _checks["CHECKS"]:
        findings, _, _ = _checks["_findings"](item, others, kind, frame, focus, np)
        for f in findings:
            strong = f.pop("_strong")
            f.pop("_global", None)
            f.pop("_difference")
            if kind == "silhouette" and not (strong or f["in_focus"] and f["peer_score"] is not None):
                continue  # Ordinary waviness cannot identify a staircase.
            f["severity"] = "review" if strong else "indicator"
            f["evidence"] = (f"Same-location {kind} signal {f['score']}, peer minimum "
                             f"{f['peer_score']}. " + ("Repeated steps are visible on a matched contour."
                             if kind == "silhouette" and strong else "Inspect the display-size crop."))
            output.append(f)
    return output


def _add_frame(report, candidates, records, frame, settings, np, Image, ImageFilter, directory,
               require_proof):
    fine_id, coarse_id, focus = report["fine_reference"], report["coarse_reference"], report["focus_region"]
    items, signatures = {}, {}
    for cid, c in candidates.items():
        out = report["candidates"][cid]
        raw = records[cid].get(frame)
        issue = None
        if not raw or raw.get("status") != "complete" or not raw.get("preview_path"):
            issue = "Missing completed preview from the requested job."
        elif ((require_proof and raw.get("comparison_valid") is not True)
              or raw.get("comparison_valid") is False or raw.get("comparison_issues")):
            issue = str(raw.get("comparison_issues") or "Render-route audit failed.")
        elif c.get("output_mode", "polygon") != "polygon" or c.get("copy_audit", {}).get("passed") is False:
            issue = "Polygon template audit failed."
        if not issue:
            try:
                item = _read_item(raw, settings, np, Image, ImageFilter)
                items[cid] = item
                route = raw.get("render_binding") or {}
                signatures[cid] = (item["size"], raw.get("preview_transform"), raw.get("material"),
                                   route.get("render_object_path"), route.get("proxy_merge_path"),
                                   raw.get("comparison_signature"), item["exclude_region"])
                out["issues"].extend(item["issues"])
                if raw.get("alpha_note"):
                    out["issues"].append(raw["alpha_note"])
            except (KeyError, OSError, ValueError) as exc:
                issue = str(exc)
        if issue:
            out["issues"].append(f"Frame {frame}: {issue}")
            out["status"] = "invalid"
    if fine_id not in items:
        report["issues"].append(f"Frame {frame}: the chosen fine reference is unavailable.")
        return
    ref = items[fine_id]
    for cid in list(items):
        if signatures[cid] != signatures[fine_id]:
            out = report["candidates"][cid]
            out["issues"].append(f"Frame {frame}: image size, material, carrier, display transform, "
                                 "overlay exclusion, or template signature differs.")
            out["status"] = "invalid"
            del items[cid]
    if len(items) < 2:
        report["issues"].append(f"Frame {frame}: paired visual review needs two comparable previews.")
        return
    w, h = ref["size"]
    allowed = np.ones((h, w), dtype=bool)
    for item in items.values():
        if item["exclude_region"]:
            l, t, r, b = _rect(item["exclude_region"], w, h)
            allowed[t:b, l:r] = False
    # A shared footprint includes features absent from a candidate being tested.
    masks = [it["mask"] for it in items.values() if it["mask"] is not None]
    field = np.logical_or.reduce(masks) & allowed if len(masks) == len(items) else allowed
    if not field.any():
        report["issues"].append(f"Frame {frame}: no observable pixels remain after the display overlay exclusion.")
        return
    for item in items.values():
        item["features"] = _visible_features(item, allowed, np) if item["origin"] in _trusted else []
    focus_box = _rect(focus, w, h) if focus else None
    report["shared_findings"].extend(_shared(items, frame, focus, np))
    for cid, item in items.items():
        out = report["candidates"][cid]
        info = {"frame": frame, "width": w, "height": h, "mask_source": item["origin"],
                "trusted_pair": item["origin"] in _trusted and ref["origin"] in _trusted,
                "metrics": {}, "local_peak": {}, "difference_maps": {}, "field_pixels": int(field.sum())}
        for name, key in (("fine", fine_id), ("coarse", coarse_id)):
            if key in items:
                png = Path(records[cid][frame]["preview_path"]).resolve()
                map_path = (png.with_name(f"{png.stem}_difference_{name}.png")
                            if key != cid and directory and png.is_relative_to(directory) else None)
                try:
                    values, peak = _compare(item, items[key], field, focus_box, np, map_path)
                except OSError as exc:
                    out["issues"].append(f"Could not write the local difference map: {exc}")
                    map_path = None
                    values, peak = _compare(item, items[key], field, focus_box, np)
                if map_path:
                    info["difference_maps"][name] = str(map_path)
                info["metrics"][name] = values
                if peak:
                    info["local_peak"][name] = peak
        out["frames"].append(info)
        peers = {k: v for k, v in items.items() if k != cid}
        # A coarse trial may blur legitimate ripples. Do not penalize an ordinary
        # trial merely because one other peer has less signal than the fine anchor.
        checks = peers if cid == fine_id else {fine_id: ref}
        found = _artifact_findings(item, checks, frame, focus, np)
        if cid == fine_id:
            # The anchor can itself be anomalous. If a peer reproduces the signal,
            # record it for inspection without withholding the anchor's visual role.
            for finding in found:
                x, y = finding["bbox"][:2]
                row, col = item["ys"].index(y), item["xs"].index(x)
                kind = finding["kind"]
                similar = [p for p, peer in peers.items()
                           if np.isfinite(peer["scores"][kind][row, col])
                           and abs(peer["scores"][kind][row, col] - finding["score"]) < _checks["CHECKS"][kind][1]]
                if similar:
                    finding["severity"] = "indicator"
                    finding["evidence"] += " Also visible in " + ", ".join(similar) + "."
        out["findings"].extend(found)
        if cid == fine_id:
            continue
        if info["trusted_pair"]:
            features = _feature_findings(ref, item, frame, focus, np)
            out["findings"].extend(features)
            for extra in _feature_findings(item, ref, frame, focus, np):
                if extra["severity"] != "loss":
                    continue
                # A feature appearing outside the fine reference might be an
                # improvement or an artifact. Test other same-shot mattes before
                # assuming that the finer reference is visually preferable.
                l, t, right, bottom = extra["bbox"]
                supporters = [key for key, peer in peers.items() if key != fine_id and peer["origin"] in _trusted
                              and any(kind == extra["kind"] and abs(box[0]-l) <= 2 and abs(box[1]-t) <= 2
                                      and abs(box[2]-right) <= 2 and abs(box[3]-bottom) <= 2
                                      for kind, _, box in peer["features"])]
                record = dict(extra, kind="additional_" + extra["kind"], severity="indicator" if supporters else "review",
                    evidence="A resolved screen feature is visible here but absent in the fine reference. "
                             "Its quality sign needs inspection.")
                out["findings"].append(record)
                if supporters:
                    anchored = report["candidates"][fine_id]["findings"]
                    if not any(f["kind"] == "reference_omission" and f["frame"] == frame
                               and abs(f["bbox"][0]-l) <= 2 and abs(f["bbox"][1]-t) <= 2 for f in anchored):
                        anchored.append(dict(record, kind="reference_omission", severity="review",
                            evidence="Multiple independent trial configurations show a resolved screen feature "
                                     "absent in the fine reference: " + ", ".join([cid] + supporters) + "."))
            split = _split_connection(ref, item, allowed, frame, focus, np)
            if split:
                out["findings"].append(split)
            retreat = _boundary_changes(ref, item, allowed, np)
            if retreat:
                area, *box = retreat[0]
                in_focus = _checks["_overlaps_focus"](box, item["size"], focus)
                region = (slice(box[1],box[3]), slice(box[0],box[2]))
                pixels = ref["mask"][region] & ~item["mask"][region] & allowed[region]
                contrast = np.abs(ref["rgb"][region].astype("int16") - item["rgb"][region])[pixels]
                if contrast.size and np.mean(contrast) >= 12:
                    out["findings"].append({"kind":"boundary_retreat", "frame":frame, "bbox":box,
                        "in_focus":in_focus, "severity":"review" if area >= (48 if in_focus else 96) else "minor",
                        "evidence":f"{area} connected reference pixels fall more than two pixels outside "
                        "the candidate silhouette. Compare this contour or thin connection at display size."})
        peak = info["local_peak"].get("fine")
        if peak and peak["mae"] >= 10:
            box = peak["bbox"]
            out["findings"].append({"kind": "display_difference", "frame": frame, "bbox": box,
                "in_focus": _checks["_overlaps_focus"](box, item["size"], focus),
                "severity": "indicator",
                "evidence": f"Largest inspected patch RGB MAE {peak['mae']:.2f}/255, "
                            f"luminance SSIM {peak['ssim']:.3f}. Appearance change has no quality sign."})


def _finish(out, expected):
    if out["status"] == "invalid" or len(out["frames"]) != expected or not expected:
        return
    frames = sorted(out["frames"], key=lambda f: f["frame"])
    for side in ("fine", "coarse"):
        rows = [f["metrics"][side] for f in frames if side in f["metrics"]]
        if rows:
            avg = lambda data, key: round(sum(r[key] for r in data) / len(data), 6)
            out["metrics"][side] = {key: avg(rows, key) for key in ("ssim", "mae")}
            focused = [r["focus"] for r in rows if r.get("focus")]
            if focused:
                out["metrics"][side]["focus"] = {key: avg(focused, key) for key in ("ssim", "mae")}
    findings = out["findings"]
    for f in findings:
        if f["kind"] not in ("stripes", "silhouette") or f["severity"] != "review":
            continue
        x, y, r, b = f["bbox"]
        nearby = [g["frame"] for g in findings if g["kind"] == f["kind"] and g["severity"] == "review"
                  and abs(g["frame"]-f["frame"]) == 1 and abs(g["bbox"][0]-x) <= r-x
                  and abs(g["bbox"][1]-y) <= b-y]
        if nearby:
            f["supporting_frames"] = sorted(set(nearby + [f["frame"]]))
            out["temporal_note"] = "A matched local difference recurs on adjacent frames. Flicker was not measured."
    if any(f["severity"] == "loss" for f in findings):
        out["status"] = "fail"
    elif not all(f["trusted_pair"] for f in frames):
        out["issues"].append("A verified liquid matte is needed for a visual pass.")
    elif any(f["severity"] == "review" for f in findings):
        out["issues"].append("Inspect the localized contour or shading change before accepting this trial.")
    else:
        out.update(status="pass", visual_tier=1 if any(f["severity"] == "minor" for f in findings) else 2)


def review_job(manifest, job):
    """Assess actual currently rendered trials; thresholds are provisional display-pixel rules."""
    settings = manifest.get("render_check_settings", {})
    focus = _checks["validate_focus_region"](settings.get("focus_region"))
    ids = list(dict.fromkeys(job["candidate_ids"]))
    candidates = {c["id"]: c for c in manifest["candidates"] if c["id"] in ids}
    frames = sorted(set(job["frames"]))
    rows = {cid: _empty() for cid in ids}
    report = {"status": "unavailable", "frames": frames, "focus_region": focus, "candidates": rows,
              "fine_reference": None, "coarse_reference": None, "shared_findings": [], "review_order": [], "issues": []}
    if not candidates or not frames:
        report["issues"].append("No requested trials or frames.")
        return report
    def params(cid):
        p = candidates[cid]["parameter_overrides"]
        return p["voxelsize"], p.get("adaptivity", 0), cid
    fine = settings["fine_reference"] if "fine_reference" in settings else min(candidates, key=params)
    coarse = settings["coarse_reference"] if "coarse_reference" in settings else max(candidates, key=params)
    if (coarse == fine or coarse not in candidates or fine not in candidates
            or any(a > b for a, b in zip(params(fine)[:2], params(coarse)[:2]))):
        coarse = None
    report.update(fine_reference=fine, coarse_reference=coarse)
    if fine not in candidates:
        report["issues"].append("This job has no eligible fine reference under its parameter limits.")
        return report
    try:
        import numpy as np
        from PIL import Image, ImageFilter
    except ImportError as exc:
        report["issues"].append(f"Image review requires NumPy and Pillow in the preview interpreter: {exc}")
        return report
    records = {cid: {r["frame"]: r for r in c.get("results", []) if r.get("job_id") == job["id"]}
               for cid, c in candidates.items()}
    directory = Path(job["directory"]).resolve() if job.get("directory") else None
    for frame in frames:
        _add_frame(report, candidates, records, frame, settings, np, Image, ImageFilter, directory,
                   manifest.get("schema_version") == 4)
    for cid, out in rows.items():
        if cid not in candidates:
            out.update(status="invalid", issues=["Candidate is absent from the session manifest."])
        _finish(out, len(frames))
        out["issues"] = list(dict.fromkeys(out["issues"]))
    ranked = [cid for cid in rows if rows[cid]["metrics"].get("fine")]
    ssim_values = sorted({rows[cid]["metrics"]["fine"]["ssim"] for cid in ranked})
    mae_values = sorted({rows[cid]["metrics"]["fine"]["mae"] for cid in ranked}, reverse=True)
    def priority(cid):
        m = rows[cid]["metrics"]
        closer_to_coarse = "coarse" in m and (m["coarse"]["ssim"] > m["fine"]["ssim"] + .01
                                               or m["coarse"]["mae"] < m["fine"]["mae"] - 1)
        ssim_rank = ssim_values.index(m["fine"]["ssim"])
        mae_rank = mae_values.index(m["fine"]["mae"])
        return (not closer_to_coarse, min(ssim_rank, mae_rank), -abs(ssim_rank - mae_rank), cid)
    report["review_order"] = sorted(ranked, key=priority)
    if coarse in ranked:
        sep = rows[coarse]["metrics"]["fine"]
        if sep["ssim"] > .99 and sep["mae"] < 1:
            report["issues"].append("The two references look similar. Their metric ranking has little separation.")
    if ranked:
        report["status"] = "complete" if all(r["status"] in ("pass", "fail") for r in rows.values()) else "partial"
    return report
