"""
PNG export for the Day Archive dashboard.

Renders the 5-page pack (transparent PNGs) for the orders held in
st.session_state.processed_orders, and offers them as zip downloads.

Key behaviour:
- Packs are streamed straight into a zip on disk and the loose PNGs are
  deleted as they go, so a big batch never holds the images in memory.
- The zip is split into PART_SIZE-order parts. Only the part you pick is
  read into memory. A pack zips to ~2.3 MB, so 200 orders is ~465 MB: the
  old version did `f.read()` on the whole zip and parked those bytes in
  st.session_state, where Streamlit's own copy doubled it and blew the
  ~1 GB Streamlit Cloud limit. A 25-order part is ~58 MB instead.
- Only the zip PATHS live in session_state, so reruns stay cheap.

Drop this file in the repo root next to dashboard_v3.py, then call:
    from png_export import render_png_section
    render_png_section(st.session_state.processed_orders)
"""

import gc
import os
import shutil
import zipfile
import tempfile

import streamlit as st

from render_pack import render_pack

# Above this many orders, warn that it's a long job.
LARGE_BATCH = 15

# Orders per zip part. Keeps any single download (and so the peak memory
# needed to serve it) to roughly PART_SIZE * 5 images.
PART_SIZE = 25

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


def _clear_parts():
    """Delete the generated zips and forget them."""
    out_dir = st.session_state.get("png_dir")
    if out_dir and os.path.basename(out_dir).startswith("dayarchive_png_"):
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
        st.info(
            f"{total} packs is a large batch ({total * 5} images). "
            f"They're written in parts of {PART_SIZE} packs so each download "
            "stays a sensible size. Leave the tab open while it renders."
        )

    # ---- Already generated: offer the parts without re-rendering ----
    parts = st.session_state.get("png_parts")
    if parts and st.session_state.get("png_sig") == sig:
        # The temp dir can disappear if the app restarted; fall back to regen.
        if all(os.path.exists(p["path"]) for p in parts):
            st.success(
                f"{st.session_state.get('png_count', 0)} PNGs ready "
                f"in {len(parts)} part(s)."
            )
            if len(parts) > 1:
                st.caption("Download each part in turn - only the part you "
                           "pick is loaded into memory.")
            labels = [
                f"Part {i + 1} of {len(parts)} - {p['orders']} packs ({_mb(p['path']):.0f} MB)"
                for i, p in enumerate(parts)
            ]
            idx = st.selectbox(
                "Choose a part to download",
                range(len(parts)),
                format_func=lambda i: labels[i],
                key="png_part_choice",
            ) if len(parts) > 1 else 0

            chosen = parts[idx]
            with open(chosen["path"], "rb") as fh:
                st.download_button(
                    label=f"📦 Download {chosen['name']}",
                    data=fh,
                    file_name=chosen["name"],
                    mime="application/zip",
                    key="png_zip_download",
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

        out_dir = tempfile.mkdtemp(prefix="dayarchive_png_")
        batches = [
            processed_orders[i:i + PART_SIZE]
            for i in range(0, total, PART_SIZE)
        ]
        parts, count, rendered = [], 0, 0

        try:
            for part_no, batch in enumerate(batches, start=1):
                zip_name = (
                    "day_archive_packs.zip" if len(batches) == 1
                    else f"day_archive_packs_part{part_no}_of_{len(batches)}.zip"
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
                    "orders": len(batch),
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
