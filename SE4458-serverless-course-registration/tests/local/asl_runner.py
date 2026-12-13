"""A tiny AWS Step Functions (ASL) interpreter used ONLY for local testing.

It executes the real statemachines/*.asl.json files against the real Lambda handlers
(with DynamoDB / S3 mocked by moto), so the workflow wiring - Parameters, ItemSelector,
ResultSelector, ResultPath, Choice rules, Parallel, Map, Retry and Catch - is verified
before deploying. Supported subset: Task, Pass, Choice, Parallel, Map, Succeed, Fail.
Retries do not sleep. The DynamoDB service integration is emulated via boto3.
"""
import copy
import datetime
import re

import boto3


class StatesError(Exception):
    def __init__(self, error, cause=""):
        super().__init__(f"{error}: {cause}")
        self.error, self.cause = error, cause


def _get(data, path):
    if path == "$":
        return data
    cur = data
    for tok in re.findall(r"\.([A-Za-z0-9_]+)|\[(\d+)\]", path[1:]):
        name, idx = tok
        try:
            cur = cur[int(idx)] if idx else cur[name]
        except (KeyError, IndexError, TypeError):
            raise StatesError("States.Runtime", f"Invalid path {path}")
    return cur


def _set(data, path, value):
    if path is None:
        return data
    if path == "$":
        return value
    data = copy.deepcopy(data)
    keys = path[2:].split(".")
    cur = data
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value
    return data


def _resolve(template, data, ctx):
    if isinstance(template, dict):
        out = {}
        for k, v in template.items():
            if k.endswith(".$"):
                out[k[:-2]] = _get(ctx, "$" + v[2:]) if v.startswith("$$") else _get(data, v)
            else:
                out[k] = _resolve(v, data, ctx)
        return out
    if isinstance(template, list):
        return [_resolve(v, data, ctx) for v in template]
    return template


def _choice_rule(rule, data):
    if "And" in rule:
        return all(_choice_rule(r, data) for r in rule["And"])
    if "Or" in rule:
        return any(_choice_rule(r, data) for r in rule["Or"])
    if "Not" in rule:
        return not _choice_rule(rule["Not"], data)
    try:
        value = _get(data, rule["Variable"])
    except StatesError:
        return False
    for op, fn in (("BooleanEquals", lambda a, b: a == b), ("StringEquals", lambda a, b: a == b),
                   ("NumericEquals", lambda a, b: a == b), ("NumericGreaterThan", lambda a, b: a > b),
                   ("IsPresent", lambda a, b: b)):
        if op in rule:
            return fn(value, rule[op])
    raise NotImplementedError(rule)


class Runner:
    def __init__(self, definition, resources, registrations_table=None):
        self.definition = definition
        self.resources = resources           # "${XFunctionArn}" -> python handler
        self.registrations_table = registrations_table
        self.trace = []                      # (state, event) for assertions / printing

    def start(self, data, name="local-exec"):
        self.ctx = {"Execution": {"Id": f"arn:local:execution:{name}", "Name": name,
                                  "StartTime": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"},
                    "State": {"EnteredTime": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"}}
        try:
            out, terminal = self._run(self.definition, data)
            return {"status": "SUCCEEDED", "output": out, "terminal": terminal, "trace": self.trace}
        except StatesError as e:
            return {"status": "FAILED", "error": e.error, "cause": e.cause, "trace": self.trace}

    # ------------------------------------------------------------------
    def _run(self, machine, data, ctx_extra=None):
        name = machine["StartAt"]
        while True:
            st = machine["States"][name]
            self.trace.append((name, "entered"))
            t = st["Type"]
            if t == "Succeed":
                return data, name
            if t == "Fail":
                err = st.get("Error") or (_get(data, st["ErrorPath"]) if "ErrorPath" in st else "Failed")
                cause = st.get("Cause") or (_get(data, st["CausePath"]) if "CausePath" in st else "")
                self.trace.append((name, f"FAIL {err}"))
                raise StatesError(err, cause)
            if t == "Choice":
                nxt = next((r["Next"] for r in st["Choices"] if _choice_rule(r, data)), st.get("Default"))
                self.trace.append((name, f"-> {nxt}"))
                name = nxt
                continue
            try:
                data = self._execute(st, data, ctx_extra)
            except StatesError as e:
                handler = next((c for c in st.get("Catch", [])
                                if "States.ALL" in c["ErrorEquals"] or e.error in c["ErrorEquals"]), None)
                if not handler:
                    raise
                self.trace.append((name, f"caught {e.error} -> {handler['Next']}"))
                data = _set(data, handler.get("ResultPath", "$"), {"Error": e.error, "Cause": e.cause})
                name = handler["Next"]
                continue
            if st.get("End"):
                return data, name
            name = st["Next"]

    def _execute(self, st, data, ctx_extra):
        ctx = {**self.ctx, **(ctx_extra or {})}
        t = st["Type"]
        effective = _resolve(st["Parameters"], data, ctx) if "Parameters" in st else data
        if t == "Pass":
            result = effective
        elif t == "Task":
            result = self._task_with_retry(st, effective)
        elif t == "Parallel":
            result = [self._run(b, effective, ctx_extra)[0] for b in st["Branches"]]
        elif t == "Map":
            items = _get(data, st.get("ItemsPath", "$"))
            proc = st.get("ItemProcessor") or st["Iterator"]
            result = []
            for i, item in enumerate(items):
                mctx = {**ctx, "Map": {"Item": {"Index": i, "Value": item}}}
                inp = _resolve(st["ItemSelector"], data, mctx) if "ItemSelector" in st else item
                result.append(self._run(proc, inp, {"Map": mctx["Map"]})[0])
        else:
            raise NotImplementedError(t)
        if "ResultSelector" in st:
            result = _resolve(st["ResultSelector"], result, ctx)
        return _set(data, st.get("ResultPath", "$"), result) if "ResultPath" in st else result

    def _task_with_retry(self, st, payload):
        attempt = 0
        while True:
            try:
                return self._invoke(st["Resource"], payload)
            except StatesError as e:
                retrier = next((r for r in st.get("Retry", [])
                                if "States.ALL" in r["ErrorEquals"] or e.error in r["ErrorEquals"]), None)
                retrier_idx = st.get("Retry", []).index(retrier) if retrier else None
                attempt += 1
                self.trace.append(("  retry", f"{e.error} attempt {attempt}"))
                if retrier is None or attempt > retrier.get("MaxAttempts", 3):
                    raise
                _ = retrier_idx

    def _invoke(self, resource, payload):
        if resource == "arn:aws:states:::dynamodb:updateItem":
            client = boto3.client("dynamodb")
            try:
                client.update_item(**payload)
            except Exception as exc:  # noqa
                raise StatesError("DynamoDB.ServiceException", str(exc))
            return {}
        fn = self.resources[resource]
        try:
            return copy.deepcopy(fn(copy.deepcopy(payload), None))
        except Exception as exc:  # noqa
            raise StatesError(type(exc).__name__, str(exc))
