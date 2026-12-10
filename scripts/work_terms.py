"""Extract hours and work location independently from an individual vacancy."""
import re

FULL_TIME = re.compile(r"\b(?:full[\s_-]*time|tempo pieno|40\s*(?:h|ore)\s+settimanali)\b", re.I)

PART_TIME = re.compile(r"\b(?:part[\s_-]*time|tempo parziale)\b", re.I)

def employment_terms(description, employment_type, mode, telecommute=False, allow_unspecified=False):
    hours = FULL_TIME.search(str(employment_type)) or FULL_TIME.search(description)
    remote = bool(mode or telecommute)
    part_time = PART_TIME.search(str(employment_type)) or PART_TIME.search(description)
    if not hours and not part_time and not remote and not allow_unspecified:
        return None
    work_mode = ("Da remoto" if telecommute else "Smart working / ibrido" if remote
                 else "In presenza" if re.search(r"\b(?:in presenza|on.site|in sede)\b", description, re.I)
                 else "Modalità non dichiarata")
    match = mode or FULL_TIME.search(description)
    evidence = description[max(0, match.start()-90):match.end()+150] if match else description[:220]
    return {"remote": remote, "fullTime": bool(hours), "mode": work_mode,
            "contract": "Full-time" if hours else "Part-time" if part_time else "", "details": evidence,
            "telecommuteEvidence": bool(telecommute), "individualTermsRead": True}
