"""Map retakes and inserts onto a locked cut without moving its running time."""

if __package__:
    from .cinema_review import timeline
else:
    from cinema_review import timeline


def conform(board, plan):
    """A replacement consumes whole named shots and must fill exactly that span.

    Each segment is either a retained part of the base or an absolute source
    in-point. Referencing one source twice never creates an extra paid take.
    """
    base = timeline(board)
    fps = base["fps"]
    if plan["fps"] != fps:
        raise ValueError("Frame rate changed")
    source = plan["sources"]
    groups = {}
    for group in plan["replace"]:
        key = group["shots"][0]
        if key in groups:
            raise ValueError(f"Duplicate replacement: {key}")
        groups[key] = group
    shots = base["shots"]
    board_out = {"title": plan["title"], "fps": fps, "total_frames": base["total"], "shots": []}
    layers = []

    def emit(key, title, start, end):
        edit = {
            "start_frame": start,
            "end_frame": end,
            "frames": end - start,
            "duration_s": (end - start) / fps,
        }
        board_out["shots"].append({"id": key, "title": title, "edit": edit})

    idx = 0
    while idx < len(shots):
        shot = shots[idx]
        key = shot["id"]
        if key not in groups:
            emit(key, shot["title"], shot["start"], shot["end"])
            idx += 1
            continue
        group = groups.pop(key)
        names = group["shots"]
        span = shots[idx : idx + len(names)]
        if [s["id"] for s in span] != names:
            raise ValueError(f"{key}: replacements must be adjacent and in order")
        start, stop = shot["start"], span[-1]["end"]
        for part in group["cut"]:
            end = part["end"]
            if type(end) is not int or not start < end <= stop:
                raise ValueError(f"{key}: insert outside edit")
            emit(part["id"], part["title"], start, end)
            if "source" in part:
                first, top = part["first"], part["top"]
                frames = source[part["source"]]["frames"]
                if type(first) is not int or not 0 <= first <= frames - (end - start):
                    raise ValueError(f"{key}: insufficient source frames")
                if type(top) is not int or not 0 <= top <= 140 or top % 2:
                    raise ValueError(f"{key}: invalid 720p crop")
                layers.append(dict(part, start=start))
            start = end
        if start != stop:
            raise ValueError(f"{key}: uncovered frames")
        idx += len(names)
    if groups:
        raise ValueError("Unknown or overlapping shots: " + ", ".join(groups))
    timeline(board_out)
    return board_out, layers
