"""Explore saved incident investigations with python -m streamlit run dashboard.py."""
import pandas as pd
import streamlit as st

from compare_systems import AGENT, agent_metrics
from prepare_cases import AGENT_PROFILE, AGENT_VERSION, read


def filters(cases):
    with st.sidebar:
        st.header("Filter incidents")
        for key, label in (("suite", "Suite"), ("dataset", "Dataset"), ("mode", "Route"), ("fault", "Fault")):
            choice = st.selectbox(label, ["All", *sorted(cases[key].unique())])
            if choice != "All":
                cases = cases[cases[key] == choice]
        prior_hit = cases.prior == cases.truth
        outcomes = {
            "All outcomes": None, "Wrong first choice": ~cases.correct,
            "Fixed a statistical miss": ~prior_hit & cases.correct,
            "Lost a correct statistical choice": prior_hit & ~cases.correct,
            "Changed statistical leader": cases.prior != cases.prediction,
            "Human review": cases.stop == "human_review", "Extra check": cases.followup,
            "API errors": cases.failures > 0,
        }
        outcome = st.selectbox("Outcome", list(outcomes))
        if outcomes[outcome] is not None:
            cases = cases[outcomes[outcome]]
        query = st.text_input("Service or incident ID", placeholder="e.g. adservice").strip()
        if query:
            fields = cases[["incident", "prior", "prediction", "truth"]]
            cases = cases[fields.apply(lambda c: c.str.contains(query, case=False, regex=False)).any(axis=1)]
        if len(cases):
            st.download_button("Download filtered cases", cases.to_csv(index=False), f"{AGENT_PROFILE}_cases.csv", "text/csv")
        st.download_button("Download all metrics", (AGENT/"metrics.json").read_bytes(),
                           f"{AGENT_PROFILE}_metrics.json", "application/json")
    return cases.sort_values(["correct", "incident"]).reset_index(drop=True)


def overview(cases, scores):
    left, right = st.columns([3, 2])
    with left:
        st.subheader("Service identification")
        group = st.selectbox("Group by", ["Suite", "Dataset", "Fault", "Route"])
        field = "mode" if group == "Route" else group.lower()
        groups = cases.groupby(field)
        table = groups.correct.agg(["size", "sum", "mean"])
        table.columns = ["Cases", "Correct", "Acc@1"]
        table["Acc@1"] *= 100
        table["P50 (s)"] = groups.seconds.median()
        table["P95 (s)"] = groups.seconds.quantile(.95)
        table.index.name = group
        st.dataframe(table.round(3), column_config={"Acc@1": st.column_config.ProgressColumn(
            min_value=0, max_value=100, format="%.2f%%")})
        st.caption("Diagnosis latency in seconds. P50 is the median. P95 is the 95th percentile.")
    with right:
        st.subheader("First-choice errors")
        misses = cases.loc[~cases.correct, "fault"].value_counts()
        if len(misses):
            st.bar_chart(misses.rename("Errors"), horizontal=True, color="#CE634B", height=220)
        else:
            st.success("All first choices matched the label.")
    st.subheader(f"{AGENT_VERSION} compared with earlier rankings")
    comparisons = []
    for name, field in [("Statistical ranking", "versus_statistics"), ("V5 hybrid", "versus_v5")]:
        d = scores[field]
        if d["n"]:
            comparisons.append({"Reference": name, "Paired": d["n"], "Reference correct": d["previous_correct"],
                                f"{AGENT_VERSION} correct": d["previous_correct"] + d["net"],
                                "Changed": d["changed"], "Fixed": d["fixed"], "Lost": d["regressed"],
                                "Net correct": d["net"]})
    st.dataframe(pd.DataFrame(comparisons), hide_index=True)
    if scores["resource_cases"]:
        st.caption(f"Service and primary resource indicator both correct in "
                   f"{scores['resource_service_and_indicator_hits']}/{scores['resource_cases']} resource incidents "
                   f"({scores['resource_joint_accuracy']:.2%}).")
    with st.expander("All metrics for this selection"):
        st.json(scores, expanded=1)


def incidents(cases):
    st.caption("Select a row to inspect its evidence. The first matching incident is shown by default.")
    table = cases[["incident", "dataset", "fault", "mode", "prior", "prediction", "truth", "rank",
                   "tool_calls", "calls", "failures", "seconds"]].copy()
    table["rank"] = table["rank"].astype(str).replace("0", ">5")
    table.columns = ["Incident", "Dataset", "Fault", "Route", "Prior", f"{AGENT_VERSION} prediction", "Actual", "Rank",
                     "Tools", "Attempts", "Failures", "Seconds"]
    selected = st.dataframe(table.round(3), hide_index=True, height=290, on_select="rerun",
                            selection_mode="single-row").selection.rows
    row = cases.iloc[selected[0] if selected and selected[0] < len(cases) else 0]
    path = AGENT/"agent"/f"{row.incident}.json"
    st.subheader(f"{row.prediction} · {row.incident}")
    st.caption(f"{row.dataset} · {row.fault} · Labeled service {row.truth} · "
               f"{row.verified}/{row.facts} verified observations · {row.seconds:.2f} s")
    if not path.exists():
        st.warning("The saved incident report is missing.")
        return
    report = read(path)
    st.write("**Ranked services**  " + " → ".join(report["ranking"]))
    if row["mode"] == "gemini":
        st.write(f"**Gemini assessment** · {row.p:.0%} confidence · {row.stop.replace('_', ' ')}")
        st.text(row.explanation)
    else:
        st.write(f"**Local hypothesis**  {row.hypothesis}")
    st.info(row.action)
    with st.expander("Source measurements", expanded=True):
        st.json(report["evidence"], expanded=2)
    for q in report["queries"]:
        with st.expander(f"{q['id']} · {q['service']} · {q['tool']}"):
            result = q["result"]
            if q["tool"] == "window" and result.get("values"):
                st.dataframe(pd.DataFrame(result["values"], index=["−60 to 0 s", "0 to 60 s", "60 to 120 s"]).T)
            elif result:
                st.json(result)
            else:
                st.warning("This check returned no evidence.")
    if "history" in report:
        with st.expander("Model decisions and confidence by step"):
            st.json(report["history"])
    for file in (path.with_suffix(".md"), path):
        if file.exists():
            st.download_button(f"Download {file.suffix[1:].upper()} report", file.read_bytes(),
                               f"{AGENT_PROFILE}_{file.name}")


def observability(cases, scores, metrics):
    st.subheader("Selected incidents")
    a, b, c, d, e = st.columns(5)
    a.metric("API attempts", scores["calls"])
    b.metric("Failed attempts", scores["failed_attempts"])
    c.metric("Known tokens", f"{scores['known_tokens']:,}")
    d.metric("P50 diagnosis", f"{scores['p50_seconds']:.3f} s")
    e.metric("P95 diagnosis", f"{scores['p95_seconds']:.3f} s")
    st.caption("Diagnosis time covers the final run of each selected incident, including waits during that run.")
    investigation = scores.get("investigation")
    if investigation:
        st.caption(f"{investigation['n']} model reviews · {investigation['followups']} extra checks · "
                   f"{investigation['human_review_rate']:.1%} flagged for human review")
        tools = pd.read_csv(AGENT/"tools.csv", dtype={"incident": str})
        tools = tools[tools.incident.isin(cases.incident)]
        groups = tools.groupby("tool")
        breakdown = groups.agg(Queries=("incident", "size"), Nonempty=("nonempty", "sum"),
                               Cited=("cited", "sum"), On_target=("target_hit", "sum"))
        breakdown["P50 (ms)"] = groups.seconds.median() * 1000
        breakdown["P95 (ms)"] = groups.seconds.quantile(.95) * 1000
        st.dataframe(breakdown.rename(columns={"On_target": "On labeled service"}).round(2))
        st.caption("Replaying a measurement verifies its value. Interpretation and action quality require review.")
    else:
        st.caption("This selection contains only local decisions.")
    st.subheader("API reliability · full run")
    api = metrics["api"]
    st.caption("All attempts across the full run. Latency uses timed responses, including failed attempts. "
               "Sidebar filters do not apply here.")
    st.dataframe(pd.DataFrame([{
        "Stage": name, "Attempts": a["attempts"], "Valid": a["statuses"].get("200", 0),
        "Failed": a["failed_attempts"], "Retries": a["retries"], "Unfinished": a["unfinished"],
        "P50 (s)": a["p50_seconds"], "P95 (s)": a["p95_seconds"], "Known tokens": a["tokens"]
    } for name, a in api.items()]).round(3), hide_index=True)
    st.write(" · ".join(f"{status} × {n}" for status, n in api["all"]["statuses"].items()))
    for name in ["tools.csv", "requests.jsonl", "confusion.csv"]:
        if (AGENT/name).exists():
            st.download_button(f"Download {name}", (AGENT/name).read_bytes(), f"{AGENT_PROFILE}_{name}")


def main():
    st.set_page_config(page_title=f"AI SRE · {AGENT_VERSION} incident review", layout="wide")
    st.title(f"{AGENT_VERSION} · Incident investigations")
    if not all((AGENT/name).exists() for name in ("metrics.json", "cases.csv", "tools.csv")):
        st.info("Run the agent evaluation to create the local dashboard data.")
        st.code(f"python compare_systems.py --{AGENT_PROFILE}", language="bash")
        return
    metrics = read(AGENT/"metrics.json")
    if metrics.get("system") != AGENT_VERSION:
        st.warning(f"Refresh the saved evaluation with python compare_systems.py --{AGENT_PROFILE}.")
        return
    cases = filters(pd.read_csv(AGENT/"cases.csv", dtype={"incident": str}))
    st.caption(f"RCAEval · {metrics['model']} · {metrics['completed']}/{metrics['expected']} reports verified")
    if cases.empty:
        st.info("No matching incidents. Change the sidebar filters to broaden the selection.")
        return
    scores = agent_metrics(cases)
    for col, (label, value) in zip(st.columns(5), [
        ("Incidents", len(cases)), ("Acc@1", f"{scores['accuracy_at_1']:.2%}"),
        ("Acc@3", f"{scores['accuracy_at_3']:.2%}"), ("MRR@5", f"{scores['mrr_at_5']:.4f}"),
        ("Verified facts", f"{scores['verified_facts']:,}/{scores['evidence_facts']:,}")
    ]):
        col.metric(label, value, border=True)
    summary, detail, health = st.tabs(["Overview", "Incidents", "Observability"])
    with summary:
        overview(cases, scores)
    with detail:
        incidents(cases)
    with health:
        observability(cases, scores, metrics)


if __name__ == "__main__":
    main()
