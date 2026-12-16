"""Shared synthetic sample processing with Panta and SEC."""

from dataclasses import replace
from math import fsum, isclose

from labdojo.simulator import liquid_model
from labdojo.simulator import molecular_samples as molecular
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.protein_characterization import CapillaryLid, NanoDSF, SEC, demo_carriers


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def finish(device, job_id):
    running = device.job_result(job_id)
    require(running["status"] == "running" and "result" not in running, "Premature instrument readout")
    device.advance_to(running["expected_finish_s"])
    return device.job_result(job_id)


def transfer(src, dst, volume_ul, *, area):
    knobs = liquid_model.validate_knobs({"tip": "new", "aspirate_height_mm": 0.0})
    return liquid_model.transfer(src, dst, None, volume_ul, knobs, liquid_model.IDEAL,
                                 well_area_mm2=area, event_key="molecular-sample-pilot")


def run_panta(catalog, original, *, peak_c=None, hold_s=0.0, seed=0, fault=False):
    device = NanoDSF(catalog[NanoDSF.key], seed=seed, faults={1: "readout_failed"} if fault else None)
    chip, _ = demo_carriers(NanoDSF.key)
    chip = replace(chip, wells={"A1": original, "A2": original})
    device.open_tray()
    device.load_plate(chip)
    device.load_lid(CapillaryLid("thermal-standard-lid"))
    device.close_tray()
    job_id = device.run_nanodsf(wells=("A1",), peak_c=peak_c, hold_s=hold_s)
    if not fault:
        device.advance_to(75.0)
        require(chip.wells["A1"] == original, "Thermal result should finalize at job completion")
    job = finish(device, job_id)
    treated = chip.wells["A1"]
    require(chip.wells["A2"] == original, "An unselected capillary was modified by the thermal demo")
    device.advance_to(job["finished_s"] + 1.0)
    require(chip.wells["A1"] == treated, "The same job applied thermal exposure more than once")
    if fault:
        require(job["status"] == "failed" and job["result"] is None, "Readout failure exposed a result")
        device.recover()
    else:
        require(job["status"] == "completed", "Thermal scan did not complete")
    device.open_tray()
    device.unload_lid()
    require(device.unload_plate() is chip, "Thermal results did not stay with the unloaded carrier")
    return chip, job


def run_sec(catalog, chip, *, seed=0):
    device = SEC(catalog[SEC.key], seed=seed)
    vial, fractions = demo_carriers(SEC.key)
    # Recover the capillary sample by ideal transfer into a buffer-filled SEC vial.
    src = chip.wells["A1"]
    moved = transfer(src, Well(100.0, 0.0), src.volume_ul, area=chip.well_area_mm2)
    require(moved.source.volume_ul == 0.0 and moved.tip.film_ul == 0.0, "Incomplete ideal recovery")
    for before, after in zip(molecular.protein_masses(src), molecular.protein_masses(moved.dest), strict=True):
        require(isclose(before, after, abs_tol=1e-10), "Thermal state changed in the transfer")
    chip.wells["A1"] = moved.source
    vial.wells["A1"] = moved.dest

    device.open_tray()
    device.load_plate(vial)
    device.extend_cassette()
    device.load_fractions(fractions)
    device.retract_cassette()
    device.close_tray()
    job = finish(device, device.run_sec())
    truth = device.truth()["jobs"][job["job_id"]]
    for name in molecular.PROTEIN_STATES:
        accounted_ng = (vial.wells["A1"].amount(name) + truth["waste_ng"].get(name, 0.0)
                        + fsum(well.amount(name) for well in fractions.wells.values()))
        require(isclose(src.amount(name), accounted_ng, abs_tol=1e-10), f"SEC failed the mass balance for {name}")
    return job["result"]["curves"][0]
