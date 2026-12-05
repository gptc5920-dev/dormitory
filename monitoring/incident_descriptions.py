def detection_description(incident_type, detection=None, detections=None, frame_shape=None):
    descriptions = {
        "person": "A person was detected in the camera view.",
        "bottle": "A bottle was detected in the camera view. Its contents cannot be determined from the detection; staff should review the evidence.",
        "possible_drinking": "A person was detected with a bottle near their mouth and a raised hand, suggesting a possible drinking gesture. The bottle's contents cannot be determined; staff should review the evidence.",
        "possible_smoke": "Possible smoke was detected in the camera view. Staff should review the evidence to confirm the event.",
        "possible_fire": "Possible fire was detected in the camera view. Staff should review the evidence to confirm the event.",
    }
    description = descriptions.get(incident_type, "An activity was detected in the camera view. Staff should review the evidence.")
    if detection is None or frame_shape is None:
        return description

    height, width = frame_shape[:2]
    x1, y1, x2, y2 = detection.box
    if width > 0 and height > 0:
        column = min(2, max(0, int(((x1 + x2) / 2) / width * 3)))
        row = min(2, max(0, int(((y1 + y2) / 2) / height * 3)))
        position = f"{('upper', 'middle', 'lower')[row]} {('left', 'center', 'right')[column]}"
        description += f" The detected area is in the {position} of the camera view."

    visible = detections or []
    counts = {kind: sum(item.incident_type == kind for item in visible) for kind in ("person", "bottle")}
    context = [f"{count} {kind}{'s' if count != 1 else ''}" for kind, count in counts.items() if count]
    if context:
        description += f" The same frame also shows detections for {', '.join(context)}; proximity or interaction is not established by these counts."
    return description


def display_incident_details(incident):
    # Only replace the exact legacy generated text, leaving edited and manual details intact.
    for detection in incident.detected_labels or []:
        if not isinstance(detection, dict) or detection.get("incident_type") != incident.incident_type:
            continue
        label, method = detection.get("label"), detection.get("method")
        if label is None or method is None:
            continue
        suffix = " Alcohol content cannot be determined; staff must review the evidence." if incident.incident_type in {"bottle", "possible_drinking"} else ""
        if incident.details == f"Automated {label}; method: {method}. Manager verification required.{suffix}":
            return detection_description(incident.incident_type)
    return incident.details
