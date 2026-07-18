"""Headless tests for the optimizer engine (no GUI / tkinter needed)."""
import os

from PIL import Image

import optimizer as core


def _make(path, size=(1000, 700), color=(180, 60, 60), fmt="JPEG", **save):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", size, color).save(path, fmt, **save)
    return path


def test_fix_extension_from_binary(tmp_path):
    # a real PNG saved with a .jpg name
    src = str(tmp_path / "src")
    _make(os.path.join(src, "mislabeled.jpg"), fmt="PNG")
    out_dir, results, cancelled = core.optimize_batch(
        [src], str(tmp_path / "out"), core.Options(fix_extension=True), name_prefix="t")
    assert not cancelled
    r = results[0]
    assert r.true_format == "PNG"
    assert r.dst.endswith("mislabeled.png")
    assert r.ext_fixed


def test_resize_longest_edge(tmp_path):
    src = _make(str(tmp_path / "big.jpg"), size=(2000, 1000))
    est = core.estimate_image(src, core.Options(
        resize=True, resize_mode="longest_edge", max_edge=500))
    assert max(est.new_size) == 500
    assert est.new_size == (500, 250)


def test_exact_keep_aspect_never_exceeds_box(tmp_path):
    src = _make(str(tmp_path / "p.jpg"), size=(800, 600))
    est = core.estimate_image(src, core.Options(
        resize=True, resize_mode="exact", exact_w=300, exact_h=300, keep_aspect=True))
    assert est.new_size[0] <= 300 and est.new_size[1] <= 300


def test_target_size_compression(tmp_path):
    src = _make(str(tmp_path / "p.jpg"), size=(1500, 1500), quality=98)
    est = core.estimate_image(src, core.Options(
        out_format="JPEG", compress=True, compress_mode="target_size",
        target_kb=50, quality_floor=40))
    assert est.new_bytes < 50_000 or est.new_bytes < est.orig_bytes


def test_strip_metadata_removes_exif(tmp_path):
    exif = Image.Exif()
    exif[0x010e] = "caption"  # ImageDescription
    src = _make(str(tmp_path / "p.jpg"), exif=exif.tobytes())
    on = core.estimate_image(src, core.Options(out_format="JPEG", compress=True,
                                               quality=90, strip_metadata=True))
    # write it and re-read to confirm exif is gone
    out, res, _ = core.optimize_batch([src], str(tmp_path / "o1"),
                                      core.Options(out_format="JPEG", compress=True,
                                                   quality=90, strip_metadata=True),
                                      name_prefix="strip")
    with Image.open(res[0].dst) as im:
        assert 0x010e not in im.getexif()


def test_background_fill_for_transparency(tmp_path):
    png = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    p = str(tmp_path / "t.png")
    png.save(p, "PNG")
    out, res, _ = core.optimize_batch([p], str(tmp_path / "o"),
                                      core.Options(out_format="JPEG", compress=True,
                                                   quality=90, bg_color="#ffffff"),
                                      name_prefix="bg")
    with Image.open(res[0].dst) as im:
        assert im.convert("RGB").getpixel((0, 0)) == (255, 255, 255)


def test_version_folder_prefix(tmp_path):
    src = _make(str(tmp_path / "src" / "a.jpg"))
    root = str(tmp_path / "out")
    d1, _, _ = core.optimize_batch([os.path.dirname(src)], root,
                                   core.Options(fix_extension=True), name_prefix="run")
    d2, _, _ = core.optimize_batch([os.path.dirname(src)], root,
                                   core.Options(fix_extension=True), name_prefix="run")
    assert os.path.basename(d1) == "run_v1"
    assert os.path.basename(d2) == "run_v2"


def test_sanitize_name():
    assert core._sanitize_name('a/b:c*?') == 'a_b_c__'
    assert core._sanitize_name('   ') == ''
    assert core.version_folder_name("web", 3) == "web_v3"
    assert core.version_folder_name("", 2) == "v2"


def test_cancel_stops_batch(tmp_path):
    src = str(tmp_path / "src")
    for i in range(4):
        _make(os.path.join(src, f"i{i}.jpg"))
    calls = {"n": 0}

    def should_cancel():
        calls["n"] += 1
        return calls["n"] > 1  # allow the first, cancel before the second

    out, res, cancelled = core.optimize_batch(
        [src], str(tmp_path / "out"), core.Options(fix_extension=True),
        name_prefix="c", should_cancel=should_cancel)
    assert cancelled
    assert len(res) == 1


def test_static_bmp_reencoded_becomes_png(tmp_path):
    # a static BMP that gets resized under "keep" must come out as a real .png
    p = str(tmp_path / "scan.bmp")
    Image.new("RGB", (800, 600), (10, 20, 30)).save(p, "BMP")
    out, res, _ = core.optimize_batch(
        [p], str(tmp_path / "out"),
        core.Options(fix_extension=True, resize=True, resize_mode="longest_edge",
                     max_edge=400),
        name_prefix="bmp")
    r = res[0]
    assert r.dst.endswith(".png")
    with Image.open(r.dst) as im:
        assert im.format == "PNG"          # bytes really are PNG
        assert max(im.size) == 400


def _animated_gif(path, size=(100, 100), colors=((255, 0, 0), (0, 255, 0), (0, 0, 255))):
    frames = [Image.new("RGB", size, c).convert("P") for c in colors]
    frames[0].save(path, "GIF", save_all=True, append_images=frames[1:],
                   duration=100, loop=0)
    return path


def test_animated_gif_preserved(tmp_path):
    p = _animated_gif(str(tmp_path / "spin.gif"))
    # even with resize + compress requested, it must be copied through intact
    out, res, _ = core.optimize_batch(
        [p], str(tmp_path / "out"),
        core.Options(fix_extension=True, resize=True, max_edge=50,
                     compress=True, compress_mode="quality", quality=50),
        name_prefix="gif")
    r = res[0]
    assert "animated-copied" in r.actions
    assert r.dst.endswith(".gif")
    with Image.open(r.dst) as im:
        assert getattr(im, "is_animated", False)
        assert im.n_frames == 3            # animation survived
        assert im.size == (100, 100)       # untouched


def test_animated_gif_wrong_extension_fixed(tmp_path):
    # animated GIF misnamed .png -> copied intact but renamed to .gif
    p = _animated_gif(str(tmp_path / "wrong.png"), size=(40, 40),
                      colors=((200, 0, 0), (0, 200, 0)))
    out, res, _ = core.optimize_batch([p], str(tmp_path / "out"),
                                      core.Options(fix_extension=True), name_prefix="w")
    r = res[0]
    assert r.dst.endswith(".gif") and r.ext_fixed
    with Image.open(r.dst) as im:
        assert im.n_frames == 2


def test_corrupt_file_is_copied(tmp_path):
    bad = tmp_path / "broken.jpg"
    bad.write_bytes(b"not an image")
    out, res, _ = core.optimize_batch([str(bad)], str(tmp_path / "out"),
                                      core.Options(fix_extension=True), name_prefix="x")
    assert res[0].status == "copied-corrupt"
    assert os.path.isfile(res[0].dst)
