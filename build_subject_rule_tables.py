"""Progressive, grouped rule tables from subject_matrix.tsv (+ probe classification).

Usage: build_subject_rule_tables.py [subject_matrix.tsv [probe_recipes.py [out.md]]]
Defaults: the files of this repository, output SUBJECT_RULE_TABLES.md.
"""
import ast
import csv
import sys
from collections import OrderedDict

SYM = {"allow": "✓", "403": "✗", "no_token": "403·nt", "404": "404", "filtered": "filt"}
ACCESS_ORDER = ["PRIVATE", "PUBLIC", "OPEN"]
SUBJECTS = ["ANONYMOUS", "USER", "USERS_ADMIN", "APP_ADMIN"]
REL_COLS = [
    "ANONYMOUS",
    "USER:none", "USER:View", "USER:Annotate", "USER:Manage",
    "USER:owner", "USER:other",
    "USER:mixed", "USER:mixed-acc needed", "USER:mixed-acc short",
    "USERS_ADMIN", "USERS_ADMIN:owner", "USERS_ADMIN:other",
    "APP_ADMIN",
]
PROBE_SYM = {"ok": "", "known": "≠", "policy": "ᴾ", "skip": "ˢ", "np": "ⁿ"}


def load_probe_rules(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            tgt = node.targets[0] if isinstance(node, ast.Assign) else node.target
            name = getattr(tgt, "id", None)
            if name in ("NO_RECIPE", "KNOWN", "POLICY_PENDING"):
                out[name] = ast.literal_eval(node.value)
            elif name == "RECIPES":
                rec = {}
                for k, v in zip(node.value.keys, node.value.values):
                    single = any(
                        kw.arg == "single_project" and getattr(kw.value, "value", False)
                        for kw in getattr(v, "keywords", [])
                    )
                    rec[ast.literal_eval(k)] = single
                out["RECIPES"] = rec
    return out


def probe_outcome(line, pr):
    op, variant = line["operation_id"], line["variant"]
    key = f"{op}[{variant}]" if variant else op
    rkey = key if key in pr["RECIPES"] or key in pr["NO_RECIPE"] else op
    mixed = line["relation"] == "mixed" or "+" in line["relation"]
    if rkey not in pr["RECIPES"]:
        return "np"
    if pr["RECIPES"][rkey] and mixed:
        return "skip"
    if rkey in pr["KNOWN"] and line["subject"] in pr["KNOWN"][rkey][0]:
        return "known"
    if (op in pr["POLICY_PENDING"] and line["subject"] == "ANONYMOUS"
            and line["decision"] == "allow" and line["access"] in ("-", "OPEN")):
        return "policy"
    return "ok"


def rel_col(line, nth_mixed_acc):
    s, r = line["subject"], line["relation"]
    if s in ("ANONYMOUS", "APP_ADMIN"):
        return s
    if "+" in r:
        return f"{s}:mixed-acc " + ("needed" if nth_mixed_acc == 0 else "short")
    if s == "USERS_ADMIN":
        return s if r in ("-", "none") else f"{s}:{r}"
    if r == "-":
        return "USER"
    return f"USER:{r}"


def gate(decs_by_access, probes=None):
    """decs_by_access: list of (access, decision[, probe]) -> 'x', or 'x x x' per access."""
    items = sorted(decs_by_access, key=lambda t: ACCESS_ORDER.index(t[0]) if t[0] in ACCESS_ORDER else -1)
    syms = []
    for it in items:
        s = SYM[it[1]]
        if probes is not None:
            s += PROBE_SYM[it[2]]
        syms.append(s)
    return syms[0] if len(set(syms)) == 1 else " ".join(syms)


def resource(line):
    return line["resource"] + (" (set)" if line["multi"] else "")


def main(src, recipes, out_path):
    lines = list(csv.DictReader(open(src, encoding="utf-8", newline=""), delimiter="\t"))
    pr = load_probe_rules(recipes)
    # tag every line: entry point label, relation column, probe outcome
    seen = {}
    for ln in lines:
        ln["ep"] = f"`{ln['operation_id']}`" + (f" ({ln['variant']})" if ln["variant"] else "")
        k = (ln["ep"], ln["subject"])
        if "+" in ln["relation"]:
            n = seen.get(k, 0)
            seen[k] = n + 1
            ln["col"] = rel_col(ln, n)
        else:
            ln["col"] = rel_col(ln, 0)
        ln["probe"] = probe_outcome(ln, pr)

    # per entry point: column -> list of (access, decision, probe)
    per_ep = OrderedDict()
    for ln in lines:
        e = per_ep.setdefault(ln["ep"], {"ep": ln["ep"], "action": ln["action"], "res": resource(ln), "cols": {}})
        e["cols"].setdefault(ln["col"], []).append((ln["access"], ln["decision"], ln["probe"]))

    out = []
    w = out.append
    w("# Grouped rule tables — subject × action → … → probe\n")
    w("_Built from `subject_matrix.tsv` and the probe classification in `QA/py/tests/probe_recipes.py` "
      "(branch `feature/subject-action-probe`). Each table adds one dimension; rows with identical "
      "cells are folded into one group._\n")
    w("Symbols: `✓` allowed, `✗` 403, `403·nt` 403 no token (FastAPI dependency), `404`, `filt` "
      "silently filtered. Three symbols = PRIVATE PUBLIC OPEN. Several answers in one cell, "
      "separated by ` / `, mean the rule is **not** decided by the columns of that table alone. "
      "Empty cell = subject/relation not applicable.\n")

    def emit(title, intro, row_key_fn, cols, cell_fn, key_names, only=None, level="##"):
        rows = OrderedDict()
        for ep, e in per_ep.items():
            if only is not None and not only(e):
                continue
            rows.setdefault(row_key_fn(e), []).append(ep)
        # build cells per row key
        built = []
        for rk, eps in rows.items():
            cells = tuple(cell_fn([per_ep[x] for x in eps], c) for c in cols)
            built.append((rk, eps, cells))
        # group row keys having the same cells (within the same first key = action)
        groups = OrderedDict()
        for rk, eps, cells in built:
            groups.setdefault((rk[0], cells), []).append((rk, eps))
        used = [i for i, c in enumerate(cols) if any(cells[i] for (_, cells) in groups)]
        w(f"{level} {title}  ({len(groups)} groups for {len(built)} rows)\n")
        w(intro + "\n")
        hdr = ["#"] + key_names + [cols[i] for i in used] + ["n entry points"]
        w("| " + " | ".join(hdr) + " |")
        w("|" + "---|" * len(hdr))
        order = sorted(groups.items(), key=lambda kv: (kv[0][0], -sum(len(e) for _, e in kv[1])))
        for num, ((act, cells), members) in enumerate(order, 1):
            keycells = []
            for j in range(len(key_names)):
                vals = list(dict.fromkeys(rk[j] for rk, _ in members))
                keycells.append(" · ".join(v.replace("|", "\\|") for v in vals))
            n = sum(len(e) for _, e in members)
            w("| " + " | ".join([str(num)] + keycells + [cells[i] for i in used] + [str(n)]) + " |")
        w("")
        return order

    def multi(cells):
        vals = list(dict.fromkeys(c for c in cells if c))
        return " / ".join(vals)

    # 1. subject x action
    def c1(es, subj):
        cells = []
        for e in es:
            for col, items in e["cols"].items():
                if col.split(":")[0] == subj:
                    cells.append(SYM[d] for _, d, _ in items)
        flat = sorted({s for g in cells for s in g}, key=list(SYM.values()).index)
        return " / ".join(flat)

    emit("1. Subject × action",
         "Every answer a subject can get for an action, whatever the resource, relation or access level.",
         lambda e: (e["action"],), SUBJECTS, c1, ["action"])

    # 2. subject x action x resource
    emit("2. Subject × action × resource",
         "Same, split by resource kind. `(set)` = several projects, each must pass.",
         lambda e: (e["action"], e["res"]), SUBJECTS, c1, ["action", "resource"])

    # 3 / 4 and their sub-tables
    def c3(es, col):
        return multi(gate(e["cols"][col]) if col in e["cols"] else "" for e in es)

    def c4(es, col):
        return multi(gate(e["cols"][col], probes=True) if col in e["cols"] else "" for e in es)

    mixed_cols = ["USER:mixed", "USER:mixed-acc needed", "USER:mixed-acc short"]
    job_cols = ["USER:owner", "USER:other", "USERS_ADMIN:owner", "USERS_ADMIN:other"]
    main_cols = [c for c in REL_COLS if c not in mixed_cols + job_cols] + ["USER"]

    def is_set(e):
        return any(c in e["cols"] for c in mixed_cols)

    def is_job(e):
        return any(c in e["cols"] for c in job_cols)

    key3 = lambda e: (e["action"], e["res"], e["ep"])  # noqa: E731
    probe_legend = (
        "Each answer is marked with the probe outcome: no mark = probed and matching, "
        "`≠` known difference (probe got another answer, see PROBE_REPORT.md), "
        "`ᴾ` decided policy not in the code yet (strict xfail), `ˢ` skipped (mixed set on a "
        "single-project recipe), `ⁿ` not probed (no recipe: external service, auth flow…)."
    )
    for num, cell_fn, keys, legend in (
        ("3", c3, ["action", "resource"], ""),
        ("4", c4, ["action", "resource", "entry points"], probe_legend + " "),
    ):
        what = "Subject × action × relation × resource" + (" × probe" if num == "4" else "")
        emit(f"{num}. {what}",
             legend + "Relation = privilege on one project; `USER` alone = no relation (resource "
             "is not a project or a job). Sets of projects and jobs have extra relations, in "
             f"{num}a / {num}b. Entry points with the same answers in every column are one group.",
             key3, main_cols, cell_fn, keys)
        emit(f"{num}a. Sets of projects — mixed relations",
             "`mixed`: same access level, one project at Manage and one at none. "
             "`mixed-acc needed` / `short`: a PRIVATE project where the user holds exactly the "
             "privilege the action needs (or one level less) + an OPEN project with none. "
             "The whole call is refused if one project fails.",
             key3, mixed_cols, cell_fn, keys, only=is_set, level="###")
        emit(f"{num}b. Jobs — owner / other",
             "Relation of the caller to the job. `APP_ADMIN` bypasses it (see the main table).",
             key3, job_cols, cell_fn, keys, only=is_job, level="###")

    open(out_path, "w", encoding="utf-8").write("\n".join(out))


if __name__ == "__main__":
    import os

    here = os.path.dirname(os.path.abspath(__file__))
    defaults = [
        os.path.join(here, "subject_matrix.tsv"),
        os.path.join(here, "QA", "py", "tests", "probe_recipes.py"),
        os.path.join(here, "SUBJECT_RULE_TABLES.md"),
    ]
    args = sys.argv[1:4]
    main(*(args + defaults[len(args):]))
