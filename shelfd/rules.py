"""Local rules: private documents (never sent to the model) and obvious media."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import INSTALLERS
from .extract import Info


@dataclass
class Decision:
    folder: str
    filename: str
    title: str = ""
    summary: str = ""
    tags: list[str] = field(default_factory=list)
    doc_type: str = ""
    confidence: float = 0.0
    previous_version: str = ""
    reason: str = ""
    source: str = "rule"   # rule | llm | private


# ---------------------------------------------------------------- private ----
NAME_PRIVATE = [
    ("keys", r"\.(pem|key|p12|pfx|ppk)$|id_rsa|id_ed25519|secret\.key|adminsdk|service[-_]?account.*\.json$"
             r"|cookies\.txt$|recovery[-_ ]?(key|codes)|backup[-_ ]?codes|credentials?\.json$|\.env$"),
    ("ids", r"aadha+r|e-?aadhaar|\bpan[-_ ]?card|\bpan\.(jpe?g|png|pdf)$|passport|birth[-_ ]?cert|voter[-_ ]?id"
            r"|driving[-_ ]?licen[cs]e|\bid[-_ ]?card"),
    ("finance", r"acct[-_ ]?statement|account[-_ ]?statement|bank[-_ ]?statement|salary|pay[-_ ]?slip|\bitr[-_v ]"
                r"|form[-_ ]?16|_ais\.|_tis\.|\bais\b|\btis\b|w-?8ben|cancel+ed[-_ ]?cheque|demat"),
    ("health", r"blood[-_ ]?(test|report)|lab[-_ ]?report|prescription|thyrocare|pathology|radiology"
               r"|medical[-_ ]?report|discharge[-_ ]?summary"),
]
TEXT_PRIVATE = [
    # \A: two phrases anywhere in the text. Without it, the search starts again at every character.
    ("keys", r"-----BEGIN (RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----|\"private_key\"\s*:"),
    ("ids", r"\A(?=.*\b\d{4}\s\d{4}\s\d{4}\b)(?=.*(UIDAI|Aadhaar|Unique Identification))"),
    ("ids", r"\A(?=.*\b[A-Z]{5}\d{4}[A-Z]\b)(?=.*(Permanent Account Number|INCOME TAX DEPARTMENT))"),
    ("ids", r"\A(?=.*Republic of India)(?=.*Passport No)"),
    ("finance", r"\A(?=.*(Account Statement|Statement of Account))(?=.*(Closing Balance|IFSC))"),
    ("finance", r"\A(?=.*Pay ?Slip)(?=.*(Net Pay|Gross))"),
    ("finance", r"\A(?=.*(INCOME TAX|Income Tax Return|ITR-\d))(?=.*(Assessment Year|Acknowledgement))"),
    ("health", r"\A(?=.*(Patient Name|Patient ID|Ref\. ?By))(?=.*(Hemoglobin|Haemoglobin|Reference Range|Biological Ref))"),
]
PRIVATE_DEST = {
    "keys": ("Personal/Keys-and-Secrets", 0.95),
    "ids": ("Personal/IDs", 0.8),
    "finance": ("Personal/Finance", 0.75),
    "health": ("Personal/Health", 0.8),
}


def private_category(info: Info) -> str | None:
    name = info.name.lower()
    for cat, pat in NAME_PRIVATE:
        if re.search(pat, name):
            return cat
    if info.kind == "key":
        return "keys"
    text = info.text[:6000]
    for cat, pat in TEXT_PRIVATE:
        if re.search(pat, text, re.S | re.I if cat != "ids" else re.S):
            return cat
    return None


def private_search_context(info: Info, folder: str) -> bool:
    """Additional local screening before a whole-library cloud backfill."""
    path = f"{folder}/{info.name}"
    if re.search(r"visa[-_ /]+applications?|identity[-_ /]+documents?|recovery[-_ /]+codes?", path, re.I):
        return True
    text = info.text
    if re.search(r"\b(?:passport|card|social security|taxpayer)[-_ ]+(?:number|no\.?|id)\b", text, re.I):
        return True
    if re.search(r"\b(?:cvv|cvc)\s*[:=]\s*\d{3,4}\b", text, re.I):
        return True
    if re.search(r"\b(?:api[_ -]?key|access[_ -]?token|client[_ -]?secret|password)[\"']?\s*[:=]\s*[\"']?"
                 r"[\w+/=-]{12,}", text, re.I):
        return True
    return bool(private_category(info))


def private_decision(info: Info, cat: str) -> Decision:
    folder, conf = PRIVATE_DEST[cat]
    name = info.name
    if cat in ("finance", "health") and not re.match(r"\d{4}-\d{2}-\d{2}_", name):
        name = f"{info.content_date}_{name}"
    return Decision(folder=folder, filename=name, title=info.title_meta or info.name,
                    summary=f"Private {cat} document (kept on this Mac, not sent to any AI).",
                    tags=["private", cat], doc_type=cat, confidence=conf,
                    reason=f"Looks like a private {cat} file; handled locally.", source="private")


# ------------------------------------------------------------------ media ----
def media_decision(info: Info) -> Decision | None:
    n, k, ym = info.name, info.kind, info.content_date[:7]
    def d(folder: str, tags: list[str], conf: float = 0.95) -> Decision:
        return Decision(folder=folder, filename=n, title=n, tags=tags, doc_type=k, confidence=conf,
                        reason="Matched a built-in media rule.")
    if re.match(r"WhatsApp (Image|Video|Audio|Document)", n) or "whatsapp" in info.source_url.lower():
        if k in ("image", "video", "audio"):
            return d(f"Media/WhatsApp/{ym}", ["whatsapp", k])
    if re.match(r"(Screenshot|Screen Shot|CleanShot|Screenshot_)", n) and k == "image":
        return d(f"Media/Screenshots/{ym}", ["screenshot"])
    if re.match(r"(Screen Recording|Cap \d{4}-\d\d-\d\d|Kooha|OBS)", n) and k == "video":
        return d("Media/Screen-Recordings", ["screen-recording"])
    if re.match(r"(ChatGPT Image|Gemini_Generated|Codex Image|DALL[·-]?E|Midjourney|Firefly)", n) and k == "image":
        return d(f"Media/AI-Generated/{ym}", ["ai-generated"])
    if k == "image" and re.match(r"(IMG|DSC|PXL|DJI|SUP|GOPR|MVIMG|PHOTO)[-_ ]?\d|\d{8}_\d{6}", n):
        return d(f"Media/Photos/By-Month/{ym}", ["photo"])
    if k == "image" and info.ext in ("heic", "heif", "dng"):
        return d(f"Media/Photos/By-Month/{ym}", ["photo"])
    if k == "video" and re.match(r"(IMG|VID|PXL|DJI|MVI|GOPR)[-_ ]?\d", n):
        return d(f"Media/Videos/{ym}", ["video"])
    if k == "installer":
        return d(INSTALLERS, ["installer"], 0.9)
    return None
