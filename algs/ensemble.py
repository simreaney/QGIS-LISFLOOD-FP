"""Run the model once per scenario, resumably: shared by the emulator and sensitivity tests.

Each scenario is a run record in a manifest -- at least `label` and `deck` (relative to
the folder) -- and is built with `lisfloodfp:buildmodel` from the caller's parameters
plus that scenario's overrides. A run whose deck is byte-for-byte identical to one an
earlier manifest recorded as completed is not run again, so a cancelled ensemble
resumes where it stopped and adding a value to a design runs only the new scenarios.
"""

import os
import time

from ..gis import emulator_io as EIO
from ..gis.runner import run_model


def previous_runs(path, load, errors=(ValueError, KeyError, OSError)):
    """Completed runs recorded in an earlier manifest at `path`, by label."""
    if not os.path.exists(path):
        return {}
    try:
        runs = load(path).get("runs", [])
    except errors:
        return {}
    out = {}
    for r in runs:
        record = r if r.get("status") == "completed" else r.get("previous")
        if record and record.get("status") == "completed" and record.get("fingerprint"):
            out[r["label"]] = {"status": "completed",
                               "fingerprint": record["fingerprint"],
                               "seconds": record.get("seconds")}
    return out


def run_all(alg, parameters, context, feedback, steps, folder, runs, save, binary,
            sim_time, threads, overrides, describe):
    """Build and run every scenario in `runs`, saving after each one.

    `overrides(run)` gives the buildmodel parameters that make the scenario,
    `describe(run)` a phrase for the log, and `save()` writes the manifest. A run may
    carry a "previous" record (see previous_runs) to be reused when its deck has not
    changed. Returns True when cancelled.
    """
    import processing          # only available inside a running QGIS

    durations = []
    for i, run in enumerate(runs):
        if feedback.isCanceled():
            return True
        steps.setCurrentStep(i)
        feedback.pushInfo("")
        feedback.pushInfo("Run %d of %d: %s" % (i + 1, len(runs), describe(run)))
        deck = os.path.join(folder, run["deck"])
        before = run.pop("previous", None)
        child = dict(parameters)
        child.update({alg.OUTPUT: deck, alg.OUTPUTS_P: [0], alg.SAVEINT: sim_time})
        child.update(overrides(run))
        built = processing.run("lisfloodfp:buildmodel", child, context=context,
                               feedback=steps, is_child_algorithm=True)
        run["fingerprint"] = EIO.deck_fingerprint(deck)

        if (before and before.get("status") == "completed"
                and before.get("fingerprint") == run["fingerprint"]
                and os.path.exists(os.path.join(built["RESULTS_FOLDER"], "res.max"))):
            run.update(status="completed", message="Reused an identical earlier run.",
                       seconds=before.get("seconds"))
            feedback.pushInfo("Reused: an identical deck already ran to completion.")
            save()
            continue

        started = time.time()
        result = run_model(binary, built["PAR_FILE"], sim_time, resroot="res",
                           results_dir=built["RESULTS_FOLDER"], threads=threads,
                           feedback=steps)
        outcome = result.outcome
        run["seconds"] = round(time.time() - started, 1)
        for warning in outcome.warnings:
            feedback.pushWarning(warning)
        if outcome.status == "cancelled":
            run.update(status="cancelled", message=outcome.message)
            save()
            return True
        run["status"] = "completed" if outcome.ok else outcome.status
        run["message"] = outcome.message
        if outcome.ok:
            durations.append(run["seconds"])
            feedback.pushInfo("%s (%.0f s)" % (outcome.message, run["seconds"]))
            remaining = len(runs) - i - 1
            if remaining:
                eta = sum(durations) / len(durations) * remaining
                feedback.pushInfo("About %s left for the remaining %d run(s)."
                                  % (duration(eta), remaining))
        else:
            feedback.reportError("%s %s" % (outcome.message, outcome.detail).strip())
            feedback.pushWarning("This scenario is left out of the results.")
        save()
    return False


def duration(seconds):
    if seconds < 90:
        return "%.0f s" % seconds
    if seconds < 5400:
        return "%.0f min" % (seconds / 60.0)
    return "%.1f h" % (seconds / 3600.0)
