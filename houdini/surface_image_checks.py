"""Compare rendered silhouettes and repeated luminance bands at matching image locations."""

# Fixed screen-space thresholds. Neither measure estimates geometric or physical error.
TILE = 48
CHECKS = {
    # Minimum signal, minimum difference from a peer, and strong signal/difference.
    "silhouette": (1.25, 0.6, 2.0, 1.0),       # apparent contour displacement, px
    "stripes": (12.0, 7.0, 24.0, 14.0),        # peak-to-peak display luminance, 0-255
}
TRUSTED_MASKS = {"object_matte", "projected_geometry", "preview_alpha"}


def validate_focus_region(region):
    if region is None:
        return None
    if (not isinstance(region, (list, tuple)) or len(region) != 4
            or any(type(v) not in (float, int) for v in region)):
        raise ValueError("focus_region requires four normalized numeric coordinates")
    x0, y0, x1, y1 = region
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValueError("focus_region must be [left, top, right, bottom] within 0..1")
    return list(map(float, region))


def _grid_starts(length, tile):
    starts = list(range(0, length - tile + 1, tile // 2))
    if starts[-1] != length - tile:
        starts.append(length - tile)
    return starts


def _load_image(paths, np, Image, ImageFilter):
    with Image.open(paths["preview_path"]) as source:
        rgb = np.asarray(source.convert("RGB"))
        alpha = (np.asarray(source.getchannel("A")) > 127
                 if paths.get("use_alpha") and "A" in source.getbands() else None)
    gray = (rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722).astype("float32")
    issues = []
    mask, origin = alpha, "preview_alpha" if alpha is not None else "none"
    if paths.get("mask_path"):
        try:
            with Image.open(paths["mask_path"]) as source:
                supplied = np.asarray(source.convert("L")) > 127
            if supplied.shape != gray.shape:
                raise ValueError("foreground mask and preview have different dimensions")
            mask, origin = supplied, paths.get("mask_source", "object_matte")
        except (OSError, ValueError) as error:
            issues.append(f"Could not use the supplied foreground mask: {error}")
    if mask is not None and (not mask.any() or mask.all()):
        issues.append("The supplied mask contains no observable foreground boundary.")
        mask, origin = None, "none"
    if mask is None:
        # Accept only a nearly uniform, dark outer border. Dark parts of the liquid
        # may merge with it and the silhouette can include other lit objects.
        border = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1])).astype("int16")
        bg = np.median(border, axis=0)
        if bg.max() <= 24 and (np.max(np.abs(border - bg), axis=1) <= 5).mean() >= 0.90:
            color_distance = np.max(np.abs(rgb.astype("int16") - bg.astype("int16")), axis=2)
            candidate = Image.fromarray(((color_distance > 10) * 255).astype("uint8"))
            # Fill single-pixel compression gaps without rounding larger contour features.
            candidate = np.asarray(candidate.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))) > 0
            if 0.002 < candidate.mean() < 0.985:
                mask, origin = candidate, "background_proxy"
    if origin == "background_proxy":
        issues.append("The dark-background mask can include other objects and omit dark liquid.")
    elif mask is None:
        issues.append("No usable liquid mask. Banding can be measured in the image, but its surface attribution is uncertain.")
    return gray, mask, origin, issues


def _contour_scores(blocks, np):
    """Measure repeated deviations; separately identify resolvable staircase edges.

    A smoothly wavy edge can have large chord errors. A staircase needs consecutive
    flat pixel runs connected by abrupt, multi-pixel jumps on the *same* edge.
    """
    result = np.zeros(len(blocks))
    ledges = np.zeros(len(blocks), dtype="uint8")
    simple_edges = np.zeros_like(ledges)
    for axis, views in enumerate((blocks, blocks.transpose(0, 2, 1))):
        transitions = views[:, 1:] != views[:, :-1]
        valid = transitions.any(axis=1)
        # A single connected boundary must be traceable through a complete run.
        # Multiple intersections, detached slivers and switches of foreground side
        # break the run. An isolated boundary jump is not periodic stair-stepping.
        unique = transitions.sum(axis=1) == 1
        edge_position = transitions.argmax(axis=1)
        changes = np.diff(edge_position, axis=1)
        span = min(32, unique.shape[1])
        for side in (0, 1):
            bit = 1 << (axis*2 + side)
            traced = unique & (views[:, 0] == side)
            continuous = np.lib.stride_tricks.sliding_window_view(traced, span, axis=1).all(axis=-1)
            simple_edges |= np.where(continuous.any(axis=1), bit, 0).astype("uint8")
            abrupt = (np.abs(changes[:, 1:-1]) >= 2) & (np.abs(changes[:, 1:-1]) <= 8)
            step = abrupt & (changes[:, :-2] == 0) & (changes[:, 2:] == 0)
            # An n-pixel scanline span has n-3 triplets of edge differences.
            counts = np.lib.stride_tricks.sliding_window_view(step, span-3, axis=1).sum(axis=-1)
            ledges |= np.where((continuous & (counts >= 3)).any(axis=1), bit, 0).astype("uint8")
        for hits in (transitions, transitions[:, ::-1]):
            line = hits.argmax(axis=1)
            r = 4
            a, mid, b = line[:, :-2*r], line[:, r:-r], line[:, 2*r:]
            usable = valid[:, :-2*r] & valid[:, r:-r] & valid[:, 2*r:]
            # Large gaps are often different objects or disjoint protrusions.
            usable &= (np.abs(a - mid) <= 10) & (np.abs(b - mid) <= 10)
            dev = (mid - (a + b) * 0.5) / np.hypot(1, (b - a) / (2*r))
            dev = np.where(usable, dev, 0)
            positive, negative = dev > 0.7, dev < -0.7
            peaks = (positive[:, 1:] & ~positive[:, :-1]).sum(axis=1)
            troughs = (negative[:, 1:] & ~negative[:, :-1]).sum(axis=1)
            support = (peaks >= 2) & (troughs >= 2) & (usable.sum(axis=1) >= 12)
            fourth_largest = np.partition(np.abs(dev), -4, axis=1)[:, -4]
            result = np.maximum(result, np.where(support, fourth_largest, 0))
    return result, ledges, simple_edges


def _band_scores(blocks, window, frequencies, np):
    weighted_mean = (blocks * window).sum(axis=(1, 2)) / window.sum()
    spectrum = np.abs(np.fft.fft2((blocks - weighted_mean[:, None, None]) * window)) ** 2
    peak = np.where(frequencies, spectrum, 0).max(axis=(1, 2))
    # Periodic texture concentrates energy at a frequency and its conjugate.
    # Broad gradients, isolated specular edges, and noise spread their energy.
    concentration = peak / np.maximum(spectrum.sum(axis=(1, 2)), 1e-8)
    return np.where(concentration >= 0.10, 4 * np.sqrt(peak) / window.sum(), 0)


def _measure(gray, mask, np, exclude_region=None):
    h, w = gray.shape
    tile = min(TILE, h, w)
    if tile < 24:
        raise ValueError("Preview is too small for the local image checks")
    xs, ys = _grid_starts(w, tile), _grid_starts(h, tile)
    shape = len(ys), len(xs)
    scores = {kind: np.full(shape, np.nan, dtype="float32") for kind in CHECKS}
    ledges = np.zeros(shape, dtype="uint8")
    simple_edges = np.zeros_like(ledges)
    taper = np.hanning(tile).astype("float32")
    window = taper[:, None] * taper[None, :]
    freq = np.fft.fftfreq(tile)
    radial = np.hypot(freq[:, None], freq[None, :])
    frequencies = (radial >= 3.5 / tile) & (radial <= 1 / 3)
    for row, y in enumerate(ys):
        allowed = np.ones(len(xs), dtype=bool)
        if exclude_region:
            allowed = np.array([not _overlaps_focus([x, y, x+tile, y+tile], (w, h), exclude_region) for x in xs])
            if not allowed.any():
                continue
        patches = np.stack([gray[y:y+tile, x:x+tile] for x in xs])
        if mask is None:
            scores["stripes"][row, allowed] = _band_scores(patches[allowed], window, frequencies, np)
            continue
        masks = np.stack([mask[y:y+tile, x:x+tile] for x in xs])
        fractions = masks.mean(axis=(1, 2))
        edge = allowed & (fractions > 0.02) & (fractions < 0.98)
        inside = allowed & (fractions >= 0.70)
        if edge.any():
            contour, steps, simple = _contour_scores(masks[edge], np)
            scores["silhouette"][row, edge] = contour
            ledges[row, edge], simple_edges[row, edge] = steps, simple
        if inside.any():
            scores["stripes"][row, inside] = _band_scores(patches[inside], window, frequencies, np)
    return scores, xs, ys, tile, ledges, simple_edges


def _overlaps_focus(bbox, size, region):
    if region is None:
        return False
    w, h = size
    l, t, r, b = region
    return bbox[0] < r*w and bbox[2] > l*w and bbox[1] < b*h and bbox[3] > t*h


def _same_edge(own, peer, row, col, x, y, np):
    if not (own["ledges"][row, col] & peer["edges"][row, col]):
        return False
    tile = own["tile"]
    a, b = (item["mask"][y:y+tile, x:x+tile] for item in (own, peer))
    # Require similar foreground AND background footprints. Two unrelated edges in
    # this tile (or a strand that a peer missed altogether) do not establish jaggies.
    for left, right in ((a, b), (~a, ~b)):
        if np.count_nonzero(left & right) < .65*np.count_nonzero(left | right):
            return False
    return True


def _findings(own, peers, kind, frame, region, np):
    values = own["scores"][kind]
    matched = [(key, item["scores"][kind]) for key, item in peers.items()
               if item["size"] == own["size"]]
    comparable = np.zeros(values.shape, dtype=bool)
    lowest = np.full(values.shape, np.inf)
    for _, other in matched:
        comparable |= np.isfinite(other)
        lowest = np.minimum(lowest, np.where(np.isfinite(other), other, np.inf))
    floor, delta, strong_floor, strong_delta = CHECKS[kind]
    valid = np.isfinite(values)
    diff = np.where(comparable, values - lowest, values)
    notable = valid & (values >= floor) & (~comparable | (diff >= delta))
    rows, cols = np.nonzero(notable)
    tile = own["tile"]
    results = []
    for row, col in zip(rows, cols):
        score = float(values[row, col])
        peer_score = float(lowest[row, col]) if comparable[row, col] else None
        ids = [key for key, other in matched if peer_score is not None and other[row, col] == peer_score]
        x, y = own["xs"][col], own["ys"][row]
        box = [x, y, x+tile, y+tile]
        strong = (peer_score is not None and score >= strong_floor and score-peer_score >= strong_delta
                  and own["origin"] in TRUSTED_MASKS and any(peers[p]["origin"] in TRUSTED_MASKS for p in ids))
        if strong and kind == "silhouette":
            strong = any(peers[p]["origin"] in TRUSTED_MASKS
                         and _same_edge(own, peers[p], row, col, x, y, np) for p in ids)
        results.append({"kind": kind, "frame": frame, "bbox": box, "score": round(score, 3),
                        "peer_score": round(peer_score, 3) if peer_score is not None else None,
                        "peer_candidates": ids, "in_focus": _overlaps_focus(box, own["size"], region),
                        "_strong": strong, "_difference": float(diff[row, col])})
    # Fixed global lead determines screening regardless of focus. Additional focus
    # information can help the user, but cannot alter an automated gate.
    results.sort(key=lambda f: (f["_strong"], f["_difference"], f["score"]), reverse=True)
    kept = results[:1]
    if kept:
        kept[0]["_global"] = True
    if region and kept and not kept[0]["in_focus"]:
        focused = next((f for f in results if f["in_focus"]), None)
        if focused:
            focused["_global"] = False
            kept.append(focused)
    trusted_comparison = any(peers[key]["origin"] in TRUSTED_MASKS and (valid & np.isfinite(other)).any()
                             for key, other in matched)
    return kept, bool((valid & comparable).any()), trusted_comparison


def _finish(candidate):
    findings = candidate["findings"]
    for f in findings:
        x, y, r, b = f["bbox"]
        supporting = {other["frame"] for other in findings if other["kind"] == f["kind"]
                      and other["_global"] and other["_strong"] and abs(other["bbox"][0]-x) <= r-x
                      and abs(other["bbox"][1]-y) <= b-y
                      and abs(other["frame"]-f["frame"]) == 1}
        f["severity"] = "strong" if f["_global"] and f["_strong"] and supporting else "review"
        f["frames"] = sorted(supporting | {f["frame"]}) if f["severity"] == "strong" else [f["frame"]]
        label = ("Repeated contour deviations (px)" if f["kind"] == "silhouette"
                 else "Periodic display-luminance contrast (0-255)")
        evidence = f"{label} measured {f['score']:.2f}."
        if f["peer_score"] is not None:
            evidence += f" Same-frame comparison measured {f['peer_score']:.2f} here."
        else:
            evidence += " No comparable foreground patch at this location."
        if f["severity"] == "strong":
            evidence += " A nearby patch also showed excess signal on an adjacent preview frame."
            if f["kind"] == "silhouette":
                evidence += " Repeated resolved steps on comparable outlines need visual review; real liquid can form these edges."
        f["evidence"] = evidence
    for finding in findings:
        del finding["_strong"], finding["_difference"], finding["_global"]
    frames = candidate["frames"]
    measured = any(any(f["measured"].values()) for f in frames)
    complete = bool(frames) and all(all(f["trusted_comparison"].values()) and f["mask_source"] in TRUSTED_MASKS
                                    for f in frames)
    candidate["measurement_status"] = "complete" if complete else "partial" if measured else "unavailable"
    # Surface outlines can genuinely corrugate. Even a staircase on comparable
    # boundaries cannot alone establish that the user's preferred detail was lost.
    if any(f["kind"] == "stripes" and f["severity"] == "strong" for f in findings):
        candidate["status"] = "flagged"
    elif findings or (measured and not complete):
        candidate["status"] = "review"
    else:
        candidate["status"] = "clear" if complete else "unavailable"
    candidate["issues"] = list(dict.fromkeys(candidate["issues"]))


def inspect_previews(candidates, focus_region=None):
    """Inspect {candidate_id: {frame: {preview_path, optional mask_path/mask_source}}}.

    Finding coordinates are top-left origin and right/bottom exclusive in original
    pixels. Optional per-frame exclude_region takes normalized coordinates for a
    known overlay. A flag requires comparative, attributed banding on adjacent frames.
    Repeated contour deviations prompt a visual review.
    """
    region = validate_focus_region(focus_region)
    output = {cid: {"status": "unavailable", "measurement_status": "unavailable", "findings": [],
                    "frames": [], "issues": []} for cid in candidates}
    report = {"status": "unavailable", "focus_region": region, "candidates": output}
    try:
        import numpy as np
        from PIL import Image, ImageFilter
    except ImportError:
        for item in output.values():
            item["issues"].append("Image checks require NumPy and Pillow in the preview interpreter.")
        return report
    inputs = {cid: {int(f): p for f, p in files.items()} for cid, files in candidates.items()}
    all_frames = sorted({f for files in inputs.values() for f in files})
    for frame in all_frames:
        items = {}
        for cid, records in inputs.items():
            candidate = output[cid]
            info = {"frame": frame, "width": None, "height": None, "mask_source": "none", "exclude_region": None,
                    "measured": dict.fromkeys(CHECKS, False), "compared": dict.fromkeys(CHECKS, False),
                    "trusted_comparison": dict.fromkeys(CHECKS, False)}
            candidate["frames"].append(info)
            if frame not in records:
                candidate["issues"].append(f"Frame {frame} has no preview for this candidate.")
                continue
            try:
                if not isinstance(records[frame], dict):
                    raise ValueError("Missing frame image paths")
                exclusion = validate_focus_region(records[frame].get("exclude_region"))
                info["exclude_region"] = exclusion
                if exclusion:
                    candidate["issues"].append("A known overlay was excluded from overlapping sample windows.")
                gray, mask, origin, issues = _load_image(records[frame], np, Image, ImageFilter)
                scores, xs, ys, tile, ledges, edges = _measure(gray, mask, np, exclusion)
            except (KeyError, OSError, ValueError, TypeError) as error:
                candidate["issues"].append(f"Frame {frame} could not be measured: {error}")
                continue
            h, w = gray.shape
            info.update(width=w, height=h, mask_source=origin,
                        measured={kind: bool(np.isfinite(scores[kind]).any()) for kind in CHECKS})
            candidate["issues"].extend(issues)
            items[cid] = {"scores": scores, "xs": xs, "ys": ys, "tile": tile,
                          "size": (w, h), "origin": origin, "mask": mask, "ledges": ledges, "edges": edges}
        for cid, own in items.items():
            candidate = output[cid]
            peers = {key: other for key, other in items.items() if key != cid}
            for kind in CHECKS:
                hits, compared, trusted = _findings(own, peers, kind, frame, region, np)
                candidate["findings"].extend(hits)
                candidate["frames"][-1]["compared"][kind] = compared
                candidate["frames"][-1]["trusted_comparison"][kind] = trusted
                if not compared:
                    candidate["issues"].append(f"Frame {frame} has no usable matched peer region for {kind}.")
    for item in output.values():
        if not item["frames"]:
            item["issues"].append("No rendered preview frames were supplied.")
        _finish(item)
    if any(item["measurement_status"] != "unavailable" for item in output.values()):
        report["status"] = "complete" if all(item["measurement_status"] == "complete" for item in output.values()) else "partial"
    return report
