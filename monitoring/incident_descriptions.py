def detection_description(incident_type):
    descriptions = {
        "person": "A person was detected in the camera view.",
        "bottle": "A bottle was detected in the camera view. Its contents cannot be determined from the detection; staff should review the evidence.",
        "possible_drinking": "A person was detected with a bottle near their mouth and a raised hand, suggesting a possible drinking gesture. The bottle's contents cannot be determined; staff should review the evidence.",
        "possible_smoke": "Possible smoke was detected in the camera view. Staff should review the evidence to confirm the event.",
        "possible_fire": "Possible fire was detected in the camera view. Staff should review the evidence to confirm the event.",
    }
    return descriptions.get(incident_type, "An activity was detected in the camera view. Staff should review the evidence.")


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
