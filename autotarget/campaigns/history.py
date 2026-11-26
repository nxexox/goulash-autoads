"""History of ad copy: every generation, rewrite, edit and rollback is appended as a version; nothing is rewritten."""

from .models import AdDraft, AdDraftVersion

Source = AdDraftVersion.Source


def record(draft: AdDraft, source: str) -> AdDraftVersion | None:
    """Appends the draft's current copy; the same copy twice in a row is not a new version."""
    business, name = draft.cluster.business, draft.cluster.name
    last = AdDraftVersion.objects.filter(business=business, group_name=name).first()
    if last and last.titles == draft.titles and last.texts == draft.texts:
        return None
    return AdDraftVersion.objects.create(
        business=business, group_name=name, titles=draft.titles, texts=draft.texts, source=source
    )


def ensure_baseline(draft: AdDraft, before: tuple[list, list] | None = None) -> None:
    """Ads written before the history existed: keep their copy as the first version before it is changed
    (`before` — the copy as it was, when the draft object already holds the new one)."""
    business, name = draft.cluster.business, draft.cluster.name
    if not AdDraftVersion.objects.filter(business=business, group_name=name).exists():
        titles, texts = before or (draft.titles, draft.texts)
        AdDraftVersion.objects.create(
            business=business, group_name=name, titles=titles, texts=texts, source=Source.GENERATED
        )


def restore(business, version: AdDraftVersion) -> AdDraft | None:
    """Puts an old copy back as a NEW version. None when the group is not in the current plan any more."""
    draft = AdDraft.objects.filter(
        cluster__business=business, cluster__name=version.group_name, is_enabled=True
    ).first()
    if draft is None:
        return None
    ensure_baseline(draft)
    draft.titles, draft.texts, draft.edited_by_user = version.titles, version.texts, True
    draft.save(update_fields=["titles", "texts", "edited_by_user"])
    record(draft, Source.ROLLBACK)
    return draft
