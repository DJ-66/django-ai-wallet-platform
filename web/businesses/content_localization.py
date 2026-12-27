"""Cached EN/ES/PT translations for public business and event content."""
import hashlib
import json
import re
from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone, translation

from auctions.models import Event
from auctions.post_localization import LocalizationOllamaProvider
from auctions.profile_localization import translate_profile_text

from .models import BusinessListing, BusinessUpdate, BusinessMedia, BusinessContentTranslation

LANGUAGES = ("en", "es", "pt")
# Keep names, URLs, contact details, dates, addresses and financial data untouched.
SPECS = {
    BusinessListing: ("business", ("description",)),
    BusinessUpdate: ("business_update", ("title", "body")),
    Event: ("event", ("title", "description")),
    BusinessMedia: ("media", ("caption",)),
}
NUMBERS = re.compile(r"\d+(?:[.,]\d+)*")


def source_fields(obj):
    return {name: getattr(obj, name) or "" for name in SPECS[type(obj)][1]}


def fingerprint(fields):
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def public_sources(model):
    now = timezone.now()
    if model is BusinessListing:
        return model.objects.filter(is_active=True).exclude(description="")
    if model is BusinessUpdate:
        return model.objects.filter(business__is_active=True, is_published=True, scheduled_for__lte=now)
    if model is Event:
        return model.objects.filter(is_published=True, is_cancelled=False).filter(
            Q(business__isnull=True) | Q(business__is_active=True)
        )
    return model.objects.filter(business__is_active=True, is_active=True, media_type="image").exclude(caption="")


def valid_payload(payload, fields):
    return (
        isinstance(payload, dict) and payload.keys() == fields.keys()
        and all(isinstance(payload[key], str) and
                (bool(payload[key].strip()) if value.strip() else payload[key] == "")
                for key, value in fields.items())
    )


def localized_field(obj, field, language=None):
    """Render only fresh cached translations. Never call the LLM in a request."""
    original = getattr(obj, field, "") or ""
    spec = SPECS.get(type(obj))
    lang = (language or translation.get_language() or "en").lower().split("-")[0]
    if not spec or field not in spec[1] or lang not in LANGUAGES or not obj.pk or not original:
        return original
    fields = source_fields(obj)
    digest = fingerprint(fields)
    cache = getattr(obj, "_fanz_business_content_cache", {})
    key = (lang, digest)
    if key not in cache:
        prefetched = getattr(obj, "_prefetched_objects_cache", {}).get("content_translations")
        if prefetched is not None:
            row = next((r for r in prefetched if r.language == lang), None)
        else:
            row = obj.content_translations.filter(language=lang).first()
        cache[key] = (
            row.translated_fields if row and row.is_complete and
            row.source_hash == digest and valid_payload(row.translated_fields, fields)
            else {}
        )
        obj._fanz_business_content_cache = cache
    return cache[key].get(field, original)


def _translate(value, language, provider):
    if not value.strip():
        return ""
    result = translate_profile_text(value, target_language=language, provider=provider)
    if not result.strip() or Counter(NUMBERS.findall(value)) != Counter(NUMBERS.findall(result)):
        raise ValueError("Translation changed numeric facts or is empty")
    return result



class _NumericRetryProvider:
    """Add strict numeric instructions without altering the shared engine."""

    def __init__(self, provider):
        self.provider = provider

    def generate_reply(self, system_prompt, history, num_predict=512):
        instructions, marker, source = system_prompt.partition(
            "\\nSOURCE:\\n".replace("\\n", "\n")
        )

        if not marker:
            raise ValueError("Unexpected localization prompt")

        guidance = (
            "\n\n"
            "IMPORTANT: Preserve every numeric literal exactly. "
            "Keep digits as digits. Do not spell numbers out. "
            "Do not convert times, prices, dates, percentages, "
            "decimal separators, or numeric values. "
            "Translate surrounding words into Brazilian Portuguese. "
            "Preserve all protected placeholders and punctuation."
        )

        return self.provider.generate_reply(
            instructions + guidance + marker + source,
            history,
            num_predict=num_predict,
        )


def _translate_business_pt(value, language, provider):
    """Recover once from a numeric mismatch in a PT business description."""
    if language != "pt":
        raise ValueError("Business Portuguese retry requires pt")

    if not value.strip():
        return ""

    result = translate_profile_text(
        value,
        target_language=language,
        provider=provider,
    )

    if not result.strip():
        raise ValueError("Translation is empty")

    if Counter(NUMBERS.findall(value)) == Counter(NUMBERS.findall(result)):
        return result

    # Only one additional attempt. The original numerical validator
    # still decides whether the result is safe to accept.
    return _translate(
        value,
        language,
        _NumericRetryProvider(provider),
    )


def next_source(model, language):
    fk = SPECS[model][0]
    handled = BusinessContentTranslation.objects.filter(
        **{f"{fk}_id": OuterRef("pk")},
        language=language, source_updated_at=OuterRef("updated_at"),
    ).filter(Q(is_complete=True) | Q(next_retry_at__gt=timezone.now()))
    return public_sources(model).annotate(
        localization_handled=Exists(handled)
    ).filter(localization_handled=False).order_by("-updated_at", "pk").first()


def _write_result(obj, language, digest, payload, error=None):
    """Current-source check after inference, with a short transactional write."""
    model = type(obj)
    fk = SPECS[model][0]
    with transaction.atomic():
        current = model.objects.select_for_update().filter(pk=obj.pk).first()
        if not current or fingerprint(source_fields(current)) != digest:
            return "stale"
        if not public_sources(model).filter(pk=current.pk).exists():
            return "stale"
        row, _ = BusinessContentTranslation.objects.select_for_update().get_or_create(
            **{fk: current}, language=language,
            defaults={"source_hash": digest, "source_updated_at": current.updated_at},
        )
        previous_attempts = row.attempt_count if row.source_hash == digest else 0
        if error and row.is_complete and row.source_hash == digest:
            # Preserve a previously accepted translation.
            return "preserved"
        row.source_hash = digest
        row.source_updated_at = current.updated_at
        row.is_complete = error is None
        row.translated_fields = payload if error is None else {}
        row.attempt_count = 0 if error is None else previous_attempts + 1
        row.last_error_type = "" if error is None else type(error).__name__[:100]
        row.next_retry_at = None if error is None else (
            timezone.now() + timedelta(minutes=min(30 * 2 ** min(previous_attempts, 6), 1440))
        )
        row.save()
        return "translated" if error is None else "retry"


def process_source(obj, language, *, provider=None, translator=None):
    if language not in LANGUAGES:
        raise ValueError("Unsupported language")
    fields = source_fields(obj)
    digest = fingerprint(fields)
    row = obj.content_translations.filter(language=language).first()
    if row and row.source_hash == digest and row.is_complete and valid_payload(row.translated_fields, fields):
        result = _write_result(obj, language, digest, row.translated_fields)
        return "reused" if result == "translated" else result
    if row and row.source_hash == digest and row.next_retry_at and row.next_retry_at > timezone.now():
        return "cooldown"
    provider = provider or LocalizationOllamaProvider()
    if translator is None:
        translator = (
            _translate_business_pt
            if type(obj) is BusinessListing and language == "pt"
            else _translate
        )
    try:
        payload = {key: translator(value, language, provider) if value.strip() else "" for key, value in fields.items()}
        if not valid_payload(payload, fields):
            raise ValueError("Incomplete translation")
    except Exception as exc:
        return _write_result(obj, language, digest, {}, error=exc)
    return _write_result(obj, language, digest, payload)


def plan_batch(limit=4):
    """At most one source-language job for each content type per cycle."""
    if not 1 <= limit <= 4:
        raise ValueError("Business localization limit must be between 1 and 4")
    jobs = []
    for model in SPECS:
        candidates = [(obj, lang) for lang in LANGUAGES if (obj := next_source(model, lang))]
        if candidates:
            # All languages of a source are eventually completed; prefer newer content.
            jobs.append(max(candidates, key=lambda pair: pair[0].updated_at))
    # Fixed default 4 keeps every content type represented; reduced limits
    # prioritize the most recently edited source across content types.
    return sorted(jobs, key=lambda pair: pair[0].updated_at, reverse=True)[:limit]


def run_batch(limit=4, *, provider=None, translator=None):
    results = Counter()
    for obj, lang in plan_batch(limit):
        results[process_source(obj, lang, provider=provider, translator=translator)] += 1
    return dict(results)


def run_worker_batch(command, options):
    """Existing worker owns the advisory lock; feature flag limits activation."""
    import os
    if options.get("username") or os.environ.get("FANZ_BUSINESS_LOCALIZATION_ENABLED") != "1":
        return
    try:
        result = run_batch()
        command.stdout.write("BUSINESS_LOCALIZATION=" + json.dumps(result, sort_keys=True))
    except Exception as exc:
        command.stderr.write("BUSINESS_LOCALIZATION_BATCH_ERROR=" + type(exc).__name__)
