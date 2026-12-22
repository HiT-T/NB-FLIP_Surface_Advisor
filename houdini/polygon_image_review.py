"""Screen measured Polygon previews in display pixels, within one matched render job."""
from pathlib import Path
import runpy


_checks = runpy.run_path(str(Path(__file__).with_name("surface_image_checks.py")))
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
        return {"ssim": 1.0, "focus": {"ssim": 1.0}
                if focus and field[focus[1]:focus[3], focus[0]:focus[2]].any() else None}, None
    am, av = a["ssim_fields"]
    bm, bv = b["ssim_fields"]
    cov = _box_mean(a["gray"] * b["gray"], np) - am*bm
    ssim = ((2*am*bm + 6.5025) / (am*am + bm*bm + 6.5025)
            * (2*cov + 58.5225) / (av + bv + 58.5225)).clip(-1, 1)
    if map_path:
        from PIL import Image
        overlay = np.zeros(field.shape, dtype="uint8")
        overlay[field] = (255*np.clip(1-ssim[field], 0, 1)).astype("uint8")
        Image.fromarray(overlay).save(map_path)

    def average(values, pixels):
        return {"ssim": float(values[pixels].mean(dtype="float64"))} if pixels.any() else None

    metric = average(ssim, field)
    metric["focus"] = None
    if focus:
        l, t, r, bot = focus
        region = (slice(t, bot), slice(l, r))
        metric["focus"] = average(ssim[region], field[region])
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
            local = average(ssim[region], pix)
            if peak is None or local["ssim"] < peak["ssim"]:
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
        if paths["use_alpha"] and "A" in source.getbands() and source.getchannel("A").getextrema()[1] == 0:
            raise ValueError("The liquid preview is fully transparent.")
        rgb = np.asarray(source.convert("RGB"))
        if mask is None and not np.any(rgb != rgb[0, 0]):
            raise ValueError("The uniform preview contains no visible liquid footprint.")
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
    fine_id, focus = report["fine_reference"], report["focus_region"]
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
        png = Path(records[cid][frame]["preview_path"]).resolve()
        map_path = (png.with_name(f"{png.stem}_difference_fine.png")
                    if cid != fine_id and directory and png.is_relative_to(directory) else None)
        try:
            values, peak = _compare(item, ref, field, focus_box, np, map_path)
        except OSError as exc:
            out["issues"].append(f"Could not write the local difference map: {exc}")
            map_path = None
            values, peak = _compare(item, ref, field, focus_box, np)
        if map_path:
            info["difference_maps"]["fine"] = str(map_path)
        info["metrics"]["fine"] = values
        if peak:
            info["local_peak"]["fine"] = peak
        out["frames"].append(info)
        if cid == fine_id:
            continue
        out["findings"].extend(_artifact_findings(item, {fine_id: ref}, frame, focus, np))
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
                supporters = [key for key, peer in items.items() if key not in (cid, fine_id) and peer["origin"] in _trusted
                              and any(kind == extra["kind"] and abs(box[0]-l) <= 2 and abs(box[1]-t) <= 2
                                      and abs(box[2]-right) <= 2 and abs(box[3]-bottom) <= 2
                                      for kind, _, box in peer["features"])]
                record = dict(extra, kind="additional_" + extra["kind"], severity="indicator" if supporters else "review",
                    evidence="A resolved screen feature is visible here but absent in the fine reference. "
                             "Its quality sign needs inspection.")
                out["findings"].append(record)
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
        if peak and peak["ssim"] < 1:
            box = peak["bbox"]
            out["findings"].append({"kind": "display_difference", "frame": frame, "bbox": box,
                "in_focus": _checks["_overlaps_focus"](box, item["size"], focus),
                "severity": "indicator",
                "evidence": f"Lowest local luminance SSIM {peak['ssim']:.3f} against the fine reference."})


def _local_decision(frame, findings, is_reference):
    if is_reference:
        return "pass", 2, "The validated fine render is the fixed reference."
    if any(item["severity"] == "loss" for item in findings):
        return "fail", None, "A resolved feature visible in the fine reference is missing."
    if not frame["trusted_pair"]:
        return "uncertain", None, "The comparison needs a verified liquid matte for both renders."
    if any(item["severity"] == "review" for item in findings):
        return "uncertain", None, "Inspect the localized contour or shading change at shot size."
    if any(item["severity"] == "minor" for item in findings):
        return "pass", 1, "The local checks found a minor difference."
    return "pass", 2, "The local checks found no unresolved issue."


def _frame_decision(frame, local, scale, is_reference):
    if is_reference or local[0] == "fail" or not frame["trusted_pair"]:
        return local
    ssim = frame["metrics"]["fine"]["ssim"]
    if ssim < 0.30:
        return "fail", None, "Fine-reference SSIM is below 0.30."
    if local[0] == "uncertain":
        if scale <= 1.00:
            return "pass", 1, "Local review promoted to tier 1 because Voxel Scale is at most 1.00."
        if ssim > 0.38:
            return "pass", 1, "Local review promoted to tier 1 because fine-reference SSIM exceeds 0.38."
    return local


def _finish(out, expected, scale, is_reference):
    if out["status"] == "invalid" or len(out["frames"]) != expected or not expected:
        return
    frames = sorted(out["frames"], key=lambda f: f["frame"])
    values = [f["metrics"]["fine"] for f in frames]
    out["metrics"]["fine"] = {"ssim": sum(v["ssim"] for v in values) / len(values)}
    focused = [v["focus"]["ssim"] for v in values if v.get("focus")]
    if focused:
        out["metrics"]["fine"]["focus"] = {"ssim": sum(focused) / len(focused)}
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
    for frame in frames:
        localized = [item for item in findings if item["frame"] == frame["frame"]]
        local = _local_decision(frame, localized, is_reference)
        state, tier, reason = _frame_decision(frame, local, scale, is_reference)
        frame.update(base_status=local[0], base_visual_tier=local[1], base_reason=local[2],
                     status=state, visual_tier=tier, decision_reason=reason)
    # All scheduled frames must qualify; one failing frame cannot be averaged away.
    severity_order = {"fail": 0, "uncertain": 1, "pass": 2}
    base = min(frames, key=lambda f: (severity_order[f["base_status"]], f["base_visual_tier"] or 0))
    limiting = min(frames, key=lambda f: (severity_order[f["status"]], f["visual_tier"] or 0))
    out.update(base_status=base["base_status"], base_visual_tier=base["base_visual_tier"],
               base_reason=f"Frame {base['frame']}: {base['base_reason']}",
               status=limiting["status"], visual_tier=limiting["visual_tier"],
               decision_reason=f"Frame {limiting['frame']}: {limiting['decision_reason']}")


def review_job(manifest, job):
    """Assess actual currently rendered trials; thresholds are provisional display-pixel rules."""
    settings = manifest.get("render_check_settings", {})
    focus = _checks["validate_focus_region"](settings.get("focus_region"))
    ids = list(dict.fromkeys(job["candidate_ids"]))
    candidates = {c["id"]: c for c in manifest["candidates"] if c["id"] in ids}
    frames = sorted(set(job["frames"]))
    rows = {cid: _empty() for cid in ids}
    report = {"status": "unavailable", "frames": frames, "focus_region": focus, "candidates": rows,
              "fine_reference": None, "shared_findings": [], "review_order": [], "issues": []}
    if not candidates or not frames:
        report["issues"].append("No requested trials or frames.")
        return report
    fine = settings.get("fine_reference")
    report["fine_reference"] = fine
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
                   manifest.get("schema_version", 0) >= 4)
    for cid, out in rows.items():
        if cid not in candidates:
            out.update(status="invalid", issues=["Candidate is absent from the session manifest."])
        else:
            scale = candidates[cid]["parameter_overrides"]["voxelsize"]
            _finish(out, len(frames), scale, cid == fine)
        out["issues"] = list(dict.fromkeys(out["issues"]))
    ranked = [cid for cid in rows if rows[cid]["metrics"].get("fine")]
    report["review_order"] = sorted(ranked, key=lambda cid: (rows[cid]["metrics"]["fine"]["ssim"], cid))
    if ranked:
        report["status"] = "complete" if all(r["status"] in ("pass", "fail") for r in rows.values()) else "partial"
    return report
