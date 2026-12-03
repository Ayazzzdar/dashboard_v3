"""Shared Shopify-order helpers used by both the birthday and memorial packs."""

import re


def merge_group_tag(order_name, note):
    """Build a '(MERGE ...)' file-name tag from a Shopify order note that asks to
    merge this order with others.

    Staff leave a note like "Merge with orders #5776, #5777 and #5779" on every
    order in a group (each note lists the *other* members). This returns a tag
    naming the whole group so the PNG files that belong together are obvious and
    identical across the group, e.g. "(MERGE 5776+5777+5778+5779)".

    Returns "" when the note is empty or is not a merge note.
    """
    text = str(note or "")
    if "merge" not in text.lower():
        return ""
    # order references in the note are written with a # (e.g. "#5776")
    nums = set(re.findall(r"#\s*(\d{3,6})", text))
    # add this order's own number so the tag is the same for every member
    m = re.search(r"\d{3,6}", str(order_name or ""))
    if m:
        nums.add(m.group())
    group = sorted({int(n) for n in nums if n})
    if len(group) < 2:
        return ""
    return "(MERGE " + "+".join(str(n) for n in group) + ")"
