from conftest import FIXTURES

from vivado_mcp import reports

R = FIXTURES / "reports"


def test_utilization_from_real_reports():
    text = reports.utilization_summary((R / "utilization_impl.rpt").read_text())
    assert text.startswith("Utilization: CLB LUTs 2/162720 (<0.01%)")
    assert "CLB Registers 4/325440" in text
    assert "DSPs" not in text  # zero rows are left out
    assert reports.utilization_summary("nothing") == "Utilization: no utilization table found"


def test_timing_from_real_report():
    text = (R / "timing_met.rpt").read_text()
    values = reports.timing_values(text)
    assert values["WNS(ns)"] == "3.498" and values["WHS(ns)"] == "0.061"
    line = reports.timing_line(text, "post-route")
    assert (
        line
        == "Timing (post-route): constraints met. WNS=3.498 ns, TNS=0.000 ns, WHS=0.061 ns, THS=0.000 ns, WPWS=1.725 ns"
    )


def test_timing_failures_and_unconstrained():
    failing = (
        (R / "timing_met.rpt")
        .read_text()
        .replace("All user specified timing constraints are met.", "Timing constraints are not met.")
    )
    assert "constraints NOT met" in reports.timing_line(failing, "x")
    assert "no clocks are constrained" in reports.timing_line("There are no user specified timing constraints.", "x")
    assert "no summary table" in reports.timing_line("", "x")


def test_power():
    assert reports.power_line((R / "power.rpt").read_text()) == (
        "Power (vectorless estimate): total 0.451 W, dynamic 0.000 W, static 0.450 W"
    )
    assert reports.power_line("") is None


def test_pdf_preview_trims_margins(tmp_path):
    from PIL import Image

    page = Image.new("RGB", (800, 1000), "white")
    page.paste((0, 0, 0), (300, 400, 500, 450))
    pdf = tmp_path / "s.pdf"
    page.save(pdf)
    png = reports.pdf_preview(pdf, width=800)
    import io

    image = Image.open(io.BytesIO(png))
    assert image.width < 300 and image.height < 120
    assert reports.pdf_preview(tmp_path / "missing.pdf") is None
