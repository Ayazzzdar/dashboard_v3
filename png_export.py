"""
PNG export for the Day Archive dashboard.

Renders the 5-page pack (transparent PNGs) for the orders held in
st.session_state.processed_orders, and offers them as zip downloads.

Key behaviour:
- Packs are streamed straight into a zip on disk and the loose PNGs are
  deleted as they go, so a big batch never holds the images in memory.
- A batch of up to SINGLE_ZIP_MAX packs comes down as one zip. Above that it
  is split into PART_SIZE-order parts and only the part you pick is read
  into memory. A pack zips to ~2.3 MB, so 200 orders is ~465 MB: the old
  version did `f.read()` on the whole zip and parked those bytes in
  st.session_state, where Streamlit's own copy doubled it and exhausted the
  container. A 25-order part is ~58 MB instead.
- Only the zip PATHS live in session_state, so reruns stay cheap.

Drop this file in the repo root next to dashboard_v3.py, then call:
    from png_export import render_png_section
    render_png_section(st.session_state.processed_orders)
"""

import gc
import os
import shutil
import uuid
import zipfile

import streamlit as st

from render_pack import render_pack

# Zips are written here and served by Streamlit straight off disk at
# app/static/... (enabled in .streamlit/config.toml). They are NOT passed
# through st.download_button, which keeps every file it serves in memory for
# the whole session - measured at ~62 MB of RSS retained per part, which is
# what made a 125-pack batch stall around the fourth download.
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_BATCH_PREFIX = "packs_"

# Above this many orders, warn that it's a long job.
LARGE_BATCH = 15

# Orders per zip part once a batch is big enough to need splitting. Keeps any
# single download (and so the peak memory needed to serve it) to roughly
# PART_SIZE * 5 images, about 58 MB.
PART_SIZE = 25

# Batches up to this many packs come down as ONE file. A pack zips to ~2.3 MB,
# so 50 packs is ~115 MB - well within what the container can hold while it
# serves the download, and it saves splitting a normal day's orders in two.
SINGLE_ZIP_MAX = 50


def _plan_part_size(total):
    """Packs per zip: one file for a normal batch, split for a big one."""
    return total if total <= SINGLE_ZIP_MAX else PART_SIZE

_STATE_KEYS = ("png_parts", "png_sig", "png_count", "png_dir")


def _rerun():
    """st.rerun() on modern Streamlit, experimental_rerun() on older."""
    fn = getattr(st, "rerun", None) or getattr(st, "experimental_rerun", None)
    if fn:
        fn()


def _orders_signature(processed_orders):
    """Cheap fingerprint so we know if the cached zips match these orders."""
    return (
        len(processed_orders),
        tuple(
            (o.get("OrderID", ""), o.get("Name", ""))
            for o in processed_orders[:50]
        ),
    )


def _new_batch_dir():
    """A fresh, unguessable folder under static/ for one batch of zips.

    The folder name carries a random token so the download URLs can't be
    guessed from outside - the zips hold customer names.
    """
    _sweep_old_batches()
    path = os.path.join(STATIC_DIR, f"{_BATCH_PREFIX}{uuid.uuid4().hex[:16]}")
    os.makedirs(path, exist_ok=True)
    return path


def _sweep_old_batches(keep=None):
    """Delete previously generated batches so the zips don't pile up on disk."""
    try:
        entries = os.listdir(STATIC_DIR)
    except OSError:
        return
    for name in entries:
        if not name.startswith(_BATCH_PREFIX):
            continue                      # never touch anything else in static/
        path = os.path.join(STATIC_DIR, name)
        if keep and os.path.abspath(path) == os.path.abspath(keep):
            continue
        shutil.rmtree(path, ignore_errors=True)


def _clear_parts():
    """Delete the generated zips and forget them."""
    out_dir = st.session_state.get("png_dir")
    if out_dir and os.path.basename(out_dir).startswith(_BATCH_PREFIX):
        shutil.rmtree(out_dir, ignore_errors=True)
    else:
        for part in st.session_state.get("png_parts") or []:
            try:
                os.remove(part["path"])
            except OSError:
                pass
    for key in _STATE_KEYS:
        st.session_state.pop(key, None)
    gc.collect()


def _mb(path):
    try:
        return os.path.getsize(path) / (1024 * 1024)
    except OSError:
        return 0.0


def render_png_section(processed_orders):
    """Render a 'Print PNGs' section for the processed orders."""
    if not processed_orders:
        return

    total = len(processed_orders)
    sig = _orders_signature(processed_orders)

    st.markdown("---")
    st.subheader("🖼️ Print PNGs")
    st.caption(
        f"Generates 5 transparent A4 @ 300dpi PNGs per pack "
        f"({total} pack(s) = {total * 5} files)."
    )

    if total > LARGE_BATCH:
        if total > SINGLE_ZIP_MAX:
            split_note = (
                f"They're written in parts of {PART_SIZE} packs so each "
                "download stays a sensible size. "
            )
        else:
            split_note = "They come down as one zip. "
        st.info(
            f"{total} packs is a large batch ({total * 5} images). "
            f"{split_note}Leave the tab open while it renders."
        )

    # ---- Already generated: offer the parts without re-rendering ----
    parts = st.session_state.get("png_parts")
    if parts and st.session_state.get("png_sig") == sig:
        # The folder can disappear if the app restarted, and parts generated by
        # an older version carry no URL; either way, regenerate rather than
        # offer a broken link.
        if all(os.path.exists(p["path"]) and p.get("url") for p in parts):
            st.success(
                f"{st.session_state.get('png_count', 0)} PNGs ready "
                f"in {len(parts)} part(s)."
            )
            # Every part gets its own link, all visible at once. These are
            # ordinary file downloads served off disk - clicking one does not
            # rerun the app and costs the server no memory, so they can be
            # clicked straight down the list. (The previous version fed one
            # st.download_button from a radio: each selection pulled the whole
            # 62 MB file into the session and the app stalled part-way down.)
            if len(parts) > 1:
                st.warning(
                    f"This batch is in {len(parts)} parts - **download every "
                    "one**. Each link is a different set of packs."
                )
            for i, part in enumerate(parts):
                span = (f"packs {part.get('first', '?')}-{part.get('last', '?')}"
                        if len(parts) > 1 else f"all {part['orders']} packs")
                label = (f"⬇️ Part {i + 1} of {len(parts)} - {span} "
                         f"({part['orders']} packs, {_mb(part['path']):.0f} MB)"
                         if len(parts) > 1 else
                         f"⬇️ Download all {part['orders']} packs "
                         f"({_mb(part['path']):.0f} MB)")
                st.link_button(label, part["url"], use_container_width=False)

            with st.expander("Links not working?"):
                st.caption(
                    "These links are served directly by the app. If one does "
                    "nothing, use the in-app download below instead - it is "
                    "slower and uses memory, so pick one part at a time."
                )
                fb_idx = st.selectbox(
                    "Part", range(len(parts)),
                    format_func=lambda i: f"Part {i + 1} of {len(parts)}",
                    key="png_fallback_choice",
                )
                if st.checkbox("Prepare this part for in-app download",
                               key="png_fallback_arm"):
                    fb = parts[fb_idx]
                    with open(fb["path"], "rb") as fh:
                        st.download_button(
                            label=f"⬇️ Download part {fb_idx + 1}",
                            data=fh,
                            file_name=fb["name"],
                            mime="application/zip",
                            key=f"png_zip_download_{fb_idx}",
                        )

            if st.button("🔄 Clear and regenerate", key="png_zip_clear"):
                _clear_parts()
                _rerun()
            return
        _clear_parts()   # stale paths, regenerate below

    # ---- Generate ----
    if st.button("🎨 Generate Print PNGs", type="primary", key="png_generate"):
        progress = st.progress(0.0)
        status = st.empty()

        out_dir = _new_batch_dir()
        part_size = _plan_part_size(total)
        batches = [
            processed_orders[i:i + part_size]
            for i in range(0, total, part_size)
        ]
        parts, count, rendered = [], 0, 0

        try:
            for part_no, batch in enumerate(batches, start=1):
                # Which packs (1-based) this part holds, so the filename itself
                # shows whether two downloads are the same part.
                first = (part_no - 1) * part_size + 1
                last = first + len(batch) - 1
                zip_name = (
                    "day_archive_packs.zip" if len(batches) == 1
                    else f"day_archive_packs_part{part_no}of{len(batches)}"
                         f"_packs{first}-{last}.zip"
                )
                zip_path = os.path.join(out_dir, zip_name)

                # Stream each pack straight into the zip on disk and delete the
                # PNGs as we go, so the images are never all held at once.
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
                    for order in batch:
                        rendered += 1
                        status.markdown(
                            f"**Rendering {rendered} of {total}** - "
                            f"{order.get('Name', '')}"
                        )
                        for path in render_pack(order, out_dir):
                            z.write(path, os.path.basename(path))
                            os.remove(path)        # free disk immediately
                            count += 1
                        progress.progress(rendered / total)
                        if rendered % 5 == 0:
                            gc.collect()           # keep peak memory down

                parts.append({
                    "path": zip_path,
                    "name": zip_name,
                    # Relative URL Streamlit serves the static folder at.
                    "url": f"app/static/{os.path.basename(out_dir)}/{zip_name}",
                    "orders": len(batch),
                    "first": first,
                    "last": last,
                })

            # Only the paths go in session_state - never the zip bytes.
            st.session_state["png_parts"] = parts
            st.session_state["png_sig"] = sig
            st.session_state["png_count"] = count
            st.session_state["png_dir"] = out_dir

            status.markdown("**All PNGs rendered**")
            progress.progress(1.0)

        except Exception as e:
            # Don't leave half-written zips and loose PNGs behind on disk.
            shutil.rmtree(out_dir, ignore_errors=True)
            st.error(f"Error rendering PNGs: {e}")
            st.exception(e)
            return
        finally:
            gc.collect()

        _rerun()   # show the download buttons
