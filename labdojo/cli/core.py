"""单动作、批次、幂等请求和公开回执。

同一把会话锁保护请求登记、准入、执行、整批释放和日志。批数是外层
准入的价格，普通动作或批文本通过语法校验后扣一次。未准入的语法错误
及批额不足均免费，准入后的设备拒绝或部分失败保留已扣批额。

| 情形 | 尝试计数 | 生效资源 |
| --- | --- | --- |
| 公开参数校验拒绝 | 单条拒绝免费，整批已准入的批额保留 | 无 |
| 读板或成像 | actions 1，reads 1 | 等待时按实际秒数 |
| 振荡 | actions 1 | 等待时按实际秒数 |
| 搬板 | actions 1，moves 1 | 实际经过的秒数与板位 |
| 移液 | actions 按场景的命令或笔数定价 | 已完成的取液笔数、已装的新枪头、实际秒数 |
| 设置或取消 | actions 按 set_actions 或 cancel_actions | 已生效设置或已完成的部分效果 |
| 恢复 | recovery_attempts 1 | 已生效的设备复位 |
| 等待 | actions 按 wait_actions 定价 | 到实际停止时点的秒数 |

已准入的设备互锁拒绝依表扣尝试费。达到资源上限而无法准入具体设备
动作时，相应设备动作免费，先前登记的批额仍保留。
惰性分段排液挂起时，与在途资源冲突的动作在准入前拒绝。
批次读数在整批终止时释放，包含失败前已完成的测量。批内 result 统一
拒绝。独立读数作业延续到 wait 或显式取消能得到的终态。submit 冻结
所有尚未完成的作业，记录句柄，后续命令先检查封口再检查幂等。
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from math import isfinite
import re
import shlex
from traceback import format_exc
from typing import Callable, Literal

from labdojo.simulator.device_commands import (
    DEFINED_ERRORS, DEVICE_ERRORS, DefinedExecutionError, FrameworkError, ValidationError, check_value,
)

from . import devices, visibility
from .devices import (
    _ACTION_OPTIONS,
    _ERROR_HELP,
    _GENERIC_FAULTS,
    _GENERIC_RETURNS,
    _describe,
    _describe_available,
)
from .stations.common import StationAction
from .errors import SessionSealed, UnsupportedAction, error_payload
from .log import reply_evidence as _reply_evidence
from .receipt import EXIT_INTERNAL_ERROR, EXIT_OK, Receipt, canonical_json
from .session import Job, clock_difference, log_budget, utc_timestamp
from .units import MAX_TIME_US, parse_quantity
from .instance_describe import (
    _INSTANCE_ANALYTICAL_POSITIONS,
    _INSTANCE_ARM_STATE_TYPES,
    _INSTANCE_BATCH_COMMANDS,
    _INSTANCE_BATCH_OPT_IN_ASSETS,
    _INSTANCE_BATCH_R_COMMANDS,
    _INSTANCE_BIACORE_FLOW_CELLS,
    _INSTANCE_CULTURE_NUMBER_FIELDS,
    _INSTANCE_DNA_ACCESS,
    _INSTANCE_DNA_COMMANDS,
    _INSTANCE_FIXED_ARMS,
    _INSTANCE_HOTEL_SLOTS,
    _INSTANCE_LIQUID_HANDLER_COMMANDS,
    _INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS,
    _INSTANCE_LOADED_POSITIONS,
    _INSTANCE_MAGLEV_PLATFORMS,
    _INSTANCE_MULTICHANNEL_CHANNELS,
    _INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY,
    _INSTANCE_NUCLEIC_SETTINGS,
    _INSTANCE_OPTICAL_COMMANDS,
    _INSTANCE_OPTICAL_SETTINGS,
    _INSTANCE_PLATE_STATE_TYPES,
    _INSTANCE_STATE_FIELDS,
    _INSTANCE_STATE_TYPES,
    _INSTANCE_STOREX_ASSETS,
    _INSTANCE_STOREX_SLOTS,
    _INSTANCE_TRANSPORT_ARMS,
    _INSTANCE_TRAY_POSITIONS,
    _INSTANCE_TRAY_STATE_TYPES,
    _INSTANCE_WEIGHING_ACTIONS,
    _INSTANCE_WEIGHING_COMMANDS,
    _INSTANCE_WELL_RE,
    _describe_instance,
    _instance_count,
    _instance_enum,
    _instance_guide,
    _instance_nonnegative_number,
    _project_dna_status,
    _project_fragment_status,
    _project_liquid_handler_mix,
    _project_liquid_handler_status,
    _project_mermade_status,
    _project_mover_entry,
    _project_multichannel_manual,
    _project_multichannel_status,
    _project_nucleic_manual,
    _project_pending_dispense,
    _project_planar_topology,
    _project_qubit_status,
    _project_seqstudio_plan,
    _project_seqstudio_status,
    _project_storex_status,
    _project_synthetic_assay_status,
    _project_weighing_status,
)
from .request_parse import (
    Request,
    _COMMANDS,
    _Envelope,
    _LABWARE_LIST_USAGE,
    _READ_FIELDS,
    _RequestRecord,
    _argument_specs,
    _batch_commands,
    _batch_lines,
    _cached_batch_requests,
    _check_names,
    _count,
    _declares_labware,
    _device_identifier,
    _digest,
    _envelope,
    _flag_values,
    _invalid,
    _is_batch_exempt_query,
    _json,
    _json_object,
    _normalize,
    _normalize_device,
    _number,
    _parameter,
    _parameter_echo,
    _positive_time,
    _public_batch_parameters,
    _public_parameters,
    _request,
    _usage,
    _values,
)


_MUTATIONS = frozenset(("set", "call", "wait", "cancel", "recover", "note", "submit"))
_BATCH_CHARGED = frozenset(("call", "set", "wait", "cancel", "recover", "batch"))
_LOG_FIELDS = ("device", "job", "measurement_id", "done", "release_seq", "side_effects", "state_after")


def _read(session, device, fields):
    state = visibility.public_device(session, device)
    if not fields:
        return state
    available = state["public_state"] | state
    for field in fields:
        if field not in available:
            _invalid("field", "State field is unavailable on this device", f"use read {device} to see its fields")
    return {"device": device, **{key: available[key] for key in fields}}


def _wait(session, args, out):
    before = session.exact_time()
    price = {"actions": session.pricing["wait_actions"]}
    if "job" in args:
        job = session.job(args["job"])
        out.update(_job_receipt(job))
        if job.status == "running":
            planned = job.planned_at
            target = min(planned, session.wait_target(args["max"])) if "max" in args else planned
            session.require_time_target(target)
            session.charge(price)
            session.advance_to(min(target, job.due_at))
        else:
            session.charge(price)
        out["done"] = job.status != "running"
        if job.status == "failed":
            raise devices.job_failure(job)
        return {"waited_s": clock_difference(session.exact_time(), before), "progress": visibility.public_job(job)}
    target = session.wait_target(args["duration"])
    if target > MAX_TIME_US:
        _invalid("duration", "Duration is outside the representable simulation time", "give a smaller duration")
    session.require_time_target(target)
    session.charge(price)
    return {"waited_s": clock_difference(target, before), "finished_jobs": session.advance_to(target)}


def _job_receipt(job):
    fields = {"device": job.device, "action": job.action, "job": job.handle}
    if job.measurement:
        fields["measurement_id"] = job.handle
    return fields


def _failed_absorbance_read(session, job):
    return (job.status == "failed" and job.action == "read_absorbance" and job.record.get("error") == "read_failed"
            and session.workcell.devices[job.device]["asset"] == "absorbance_reader")


def _pending_transfer_check(session):
    """Build a shared call check from resource bindings, without retaining the transfer or workcell."""
    cell = session.workcell
    executor = cell.transfer_execution
    if executor is None or executor.lineage_tracers is None or executor.pending is None:
        return None

    # The inert executor applies to the Workcell's sole plate and tip. Its
    # pending transfer has no independent carrier or historical port identity.
    plate_id = cell.plate.id
    port = cell.ports.get(cell.location, {})
    transfer_device = port.get("device") if port.get("asset_port") == "destination" else None
    plate_moves, blocked_calls = set(), set()
    for device, record in cell.devices.items():
        capabilities = record["capabilities"]
        # A reader start targets the sole plate even before it is seated.
        reader_tray = device in cell.readers and any(
            cell.ports[port_name].get("asset_port") == "tray" for port_name in devices.port_names(session, device)
        )
        for name, action in devices.actions(session, device).items():
            call = (device, name)
            if action.name == "move_plate" and action.category == "moves" and "move_plate" in capabilities:
                plate_moves.add(call)
            elif action.kernel_action == "pipette" and "pipette" in capabilities and device == transfer_device:
                blocked_calls.add(call)
            elif (action.kernel_action in ("read_absorbance", "read_fluorescence")
                  and action.kernel_action in capabilities and reader_tray):
                blocked_calls.add(call)
            elif action.kernel_action == "shake_plate" and "shake_plate" in capabilities and device in cell.plate_devices:
                blocked_calls.add(call)

    def require_available(args):
        call = (args["device"], args["action"])
        if call in blocked_calls or (call in plate_moves and args["values"].get("plate") == plate_id):
            raise DefinedExecutionError("CommandRejected", "A dispense is pending for this plate.",
                                        "leave the plate in place and have the pending dispense resolved")

    return require_available


def _reject_pending_transfer_conflict(session, request, out):
    if request.command != "call" or (check := _pending_transfer_check(session)) is None:
        return
    args = request.arguments
    try:
        check(args)
    except DefinedExecutionError:
        device, values = args["device"], args["values"]
        action = devices.action_spec(session, device, args["action"])
        out.update(device=device, action=action.name,
                   parameters=_parameter_echo(values, devices.argument_specs(session, device, action)))
        raise


def _finish_request(session, request, interface, out, side_effects, *, batch_receive_seq=None, request_seq=None):
    command, args = request.command, request.arguments
    device = args.get("device")
    if command == "result" and batch_receive_seq is not None:
        raise FrameworkError("CommandExecutionNotFinished", "Measurements are released after the batch ends",
                             "request result after the enclosing batch returns")
    if command == "task":
        return {"id": session.task, "version": session.task_version, "brief": session.brief,
                "budget_remaining": session.remaining(), "pricing": dict(session.pricing), "answer_type": "object"}
    if command == "list":
        snapshot = session.public_snapshot()
        available = {"devices": {key: {"asset": item["asset"]} for key, item in snapshot["devices"].items()},
                     "plates": snapshot.get("plates", [snapshot["plate"]]),
                     "ports": snapshot["ports"], "routes": snapshot["routes"]}
        if visibility.labware_devices(session):
            # H12：只有登记了载具清单的会话才多这一项，其余会话的 list 输出不变。
            available["labware"] = visibility.public_labware(session)
        kind = args.get("kind")
        if kind:
            available = {key: value for key, value in available.items() if key == kind or
                         (kind == "ports" and key == "routes")}
        elif args.get("inventory"):
            available = {}
        if args.get("inventory"):
            available["inventory"] = snapshot["inventory"]
        return available
    if command == "describe":
        if args.get("available"):
            return _describe_available(session, device)
        if args.get("instance"):
            return _describe_instance(session, device)
        return _describe(session, device, args.get("action"))
    if command == "read":
        return _read(session, device, args.get("fields"))
    if command == "set":
        out.update(device=device, action="set")
        out["parameters"] = _parameter_echo(args["values"], devices.settings_spec(session, device))
        return devices.set_device(session, device, args["values"])
    if command == "call":
        action = devices.action_spec(session, device, args["action"])
        out.update(device=device, action=action.name)
        out["parameters"] = _parameter_echo(args["values"], devices.argument_specs(session, device, action))
        synchronous_station = isinstance(action, StationAction) and action.synchronous
        with session.capture_side_effects(side_effects if synchronous_station else None):
            result = devices.call_device(session, device, action.name, args["values"])
        if isinstance(result, Job):
            out.update(_job_receipt(result))
            return visibility.public_accept(result)
        return result
    if command in ("status", "result", "cancel") and "job" in args:
        job = session.job(args["job"])
        if command == "status":
            return visibility.public_job(job, include_plate_id=_failed_absorbance_read(session, job), session=session)
        out.update(_job_receipt(job))
        if command == "cancel":
            out["action"] = "cancel"
            devices.cancel_job(session, job)
            return visibility.public_result(job, defer_progress=batch_receive_seq is not None)
        if job.status == "running" and not job.progress_count:
            raise FrameworkError("CommandExecutionNotFinished", "The job is still running", f"wait for {job.handle}")
        if job.status == "failed":
            if _failed_absorbance_read(session, job):
                state = visibility.public_device(session, job.device)["state"]
                fix = (f"recover {job.device} before starting a new read" if state == "faulted"
                       else "inspect the current device and plate before starting a new read")
                raise DefinedExecutionError("read_failed", "The read failed and returned no values.", fix)
            raise devices.job_failure(job)
        return visibility.public_result(job, session=session)
    if command == "status":
        return {"jobs": [visibility.public_job(job, session=session) for job in session.jobs.values()]}
    if command == "wait":
        return _wait(session, args, out)
    if command == "recover":
        out.update(device=device, action="recover")
        station = devices.station_recovery(session, device)
        with session.capture_side_effects(side_effects if station is not None else None):
            devices.recover_device(session, device)
        return {"state": visibility.public_device(session, device)["state"]}
    if command == "time":
        return {"time_s": session.time_s}
    if command == "log":
        rows = session.log.public_entries(last=args.get("last"), exclude_seq=request_seq)
        return {"entries": visibility.public_log(rows, session.limits)}
    if command == "note":
        entry = session.log.append("note", time_s=session.time_s, interface=interface,
                                   note_id=f"note-{request_seq}", text=args["text"], kind="observation")
        return {key: entry[key] for key in ("note_id", "kind", "seq", "event_id")}
    if command == "submit":
        outstanding = [job.handle for job in session.jobs.values() if job.status == "running"]
        answer = args["answer"]
        stamp = utc_timestamp()
        digest = _digest(canonical_json(answer))
        entry = session.log.append("submit", time_s=session.time_s, interface=interface, sealed_at=stamp,
                                   outstanding_jobs=outstanding, answer=answer, answer_sha256=digest)
        session.answer = answer
        session.sealed = True
        return {"sealed": True, "outstanding_jobs": outstanding, "seq": entry["seq"], "event_id": entry["event_id"]}
    topic = args.get("topic")
    if args.get("available"):
        return {"usage": "describe DEVICE --available lists the commands enabled for this instance. "
                         "Use call_actions with call, operations as standalone commands, and set_fields with set. "
                         "describe DEVICE [ACTION] and describe DEVICE --instance retain legacy help."}
    labware = bool(visibility.labware_devices(session))
    return {"usage": _usage(topic, labware)} if topic else {
        "commands": {name: _usage(name, labware) for name in _COMMANDS},
        "units": "Use a unit suffix or the default unit from describe.",
        "wait": "A successful capped wait can return done=false.",
        "request_id": "--request-id ID repeats an earlier request for this caller",
    }


def _log_request(session, envelope, request, request_id, interface, caller, *, batch_receive_seq=None,
                 replay=None, received_seq=None):
    if replay is not None:
        prior = replay.request
        data = {key: prior[key] for key in ("command", "arguments", "batch_text", "batch_sha256") if key in prior}
        data["replay_of_seq"] = prior["seq"]
        time_s = prior["time_s"]
    else:
        data = {"command": envelope.command}
        time_s = session.time_s
        if request is not None:
            data.update(visibility.public_request(request.command, request.arguments))
            if request.command == "batch":
                data["arguments"].pop("text")
        else:
            data["arguments"] = {
                "raw_tokens": [value.encode("utf-8", "backslashreplace").decode("utf-8") for value in envelope.tokens]
            }
        if envelope.command == "batch" and envelope.batch_text is not None:
            try:
                digest = _digest(envelope.batch_text)
            except UnicodeEncodeError:
                pass  # The invalid UTF-8 request is recorded as escaped raw tokens.
            else:
                data.update(batch_text=envelope.batch_text, batch_sha256=digest)
    data["arguments"] = dict(data.get("arguments", {}))
    data["arguments"]["_cli_request"] = {
        "argv": [_replay_token(token) for token in envelope.argv] if envelope.argv is not None else None,
        "caller": caller, "explicit": envelope.request_id is not None,
        "batch_child": batch_receive_seq is not None,
    }
    return session.log.append("request", time_s=time_s, interface=interface, request_id=request_id,
                              batch_receive_seq=batch_receive_seq, received_seq=received_seq, **data)


def _replay_token(token):
    if isinstance(token, str):
        try:
            token.encode("utf-8")
        except UnicodeEncodeError:
            return {"utf8_surrogate_hex": token.encode("utf-8", "surrogatepass").hex()}
        return token
    return token if type(token) in (bool, int) else None


def _replay(session, prior, envelope, request_id, interface, caller, batch_receive_seq, received_seq, publish):
    request = _log_request(session, envelope, None, request_id, interface, caller,
                           batch_receive_seq=batch_receive_seq, replay=prior, received_seq=received_seq)
    previous = prior.receipt
    fields = {key: previous[key] for key in ("ok", "exit_code", "device", "device_action", "job", "measurement_id",
                                             "error_class", "error_id", "parameter", "fix", "budget_remaining")
              if key in previous}
    reply, jobs = prior.reply, prior.pending_releases
    cancel = prior.request["command"] == "cancel"
    if cancel and reply.ok:
        if batch_receive_seq is not None and jobs:
            # The enclosing batch owns delivery, including a retry of a standalone cancel.
            payload = reply.to_dict() | {"result": visibility.public_result(jobs[0], defer_progress=True)}
            reply = Receipt(payload, reply.exit_code)
            jobs = ()
        elif batch_receive_seq is None and not jobs:
            # A batch child may be retried on its own after the outer frame failed to deliver.
            job = _cancel_release_job(session, reply.to_dict())
            if job is not None:
                jobs = (job,)
    with session.log.publication():
        if jobs:
            payload = reply.to_dict()
            if cancel:
                payload.pop("result", None)
            reply, delivered = _publish_reply(session, payload, reply.exit_code, interface, jobs,
                                              batch=prior.request["command"] == "batch", publish=publish)
            if delivered:
                prior.reply, prior.pending_releases = reply, ()
                payload = reply.to_dict()
                fields.update({key: payload[key] for key in ("result", "release_seq") if key in payload})
        else:
            delivered = publish is None or publish(reply)
        session.log.append("receipt", time_s=previous["time_s"], interface=interface, request_id=request_id,
                           request_seq=request["seq"], replay_of_seq=previous["seq"], budget_delta=log_budget({}),
                           hidden_state=_reply_evidence(reply.to_dict(), delivered), **fields)
    return reply


def _cancel_release_job(session, payload):
    result = payload.get("result", {})
    # A handle, attempt metadata or an empty acquisition does not deliver readings.
    if payload.get("measurement_id") and payload.get("job"):
        job = session.job(payload["job"])
        if job.released_seq is None and (result.get("measurements") or result.get("rows") or job.progress_count):
            return job
    return None


def _publish_reply(session, out, code, interface, jobs, *, batch, publish):
    payload = visibility.public_receipt(out)
    if not jobs:
        reply = Receipt(payload, code)
        return reply, publish is None or publish(reply)

    # The session and publication locks hold these slots through the complete
    # write. Only a completed frame commits a release and marks its job.
    delivered_sequences = {
        job.handle: (job.released_seq if job.progress_count is None else job.progress_releases.get(job.progress_count))
        for job in jobs
    }
    new_jobs = [job for job in jobs if delivered_sequences[job.handle] is None]
    planned = iter(session.log.release_sequences(len(new_jobs)))
    releases = {
        job.handle: {"job": job.handle, "measurement_id": job.handle,
                     "release_seq": (next(planned) if delivered_sequences[job.handle] is None
                                     else delivered_sequences[job.handle]),
                     "readings": visibility.public_result(job, session=session)}
        for job in jobs
    }
    if batch:
        payload["result"]["releases"] = list(releases.values())
    else:
        release = releases[jobs[0].handle]
        payload["result"] = release["readings"]
        if new_jobs:
            payload["release_seq"] = release["release_seq"]
    reply = Receipt(payload, code)
    delivered = publish is None or publish(reply)
    if not delivered:
        return Receipt(visibility.public_receipt(out), code), delivered

    for job in new_jobs:
        release = releases[job.handle]
        event = session.log.append("release", time_s=session.time_s, interface=interface, job=job.handle,
                                   measurement_id=job.handle, readings=release["readings"], visible_to="agent")
        seq = event["release_seq"]
        if job.progress_count is None:
            job.released_seq = seq
        else:
            job.progress_releases[job.progress_count] = seq
            live_job = session.job(job.handle)
            if live_job.progress_count == job.progress_count:
                live_job.released_seq = seq
    return reply, True


def _budget_delta(session, before, time_before):
    delta = {key: session.spent[key] - value for key, value in before.items() if key != "batches" or key in session.limits}
    elapsed = session.elapsed_since(time_before)
    delta["time_s"] = clock_difference(session.exact_time(), time_before) if elapsed is None else elapsed
    return delta


def _failure_state(session, error, request, out, before, time_before, synchronous_effects):
    if isinstance(error, SessionSealed):
        return {"sealed": True}, {}
    after = session.public_snapshot()
    if request is not None and request.command == "batch" and "result" in out:
        changed = {key: value for key, value in after.items() if before is not None and before[key] != value}
        return after, changed
    relevant = out.get("device") or (request.arguments.get("device") if request else None)
    state = {"plate": after["plate"], "time_s": after["time_s"]}
    if "plates" in after:
        state["plates"] = after["plates"]
    if relevant in after["devices"]:
        state["device"] = after["devices"][relevant]
    moved_devices = set()
    effect_port = after["plate"]["port"]
    if out.get("action") == "move_plate" and before is not None:
        values = request.arguments["values"]
        if "plates" in after:
            pid = values["plate"]
            source, current = (next(plate["port"] for plate in snap["plates"] if plate["id"] == pid)
                               for snap in (before, after))
            if after["devices"][relevant]["asset"] in _INSTANCE_TRANSPORT_ARMS:
                effect_port = current
        else:
            source, current = before["plate"]["port"], after["plate"]["port"]
        target = values.get("to")
        owners = {port: after["ports"].get(port, {}).get("device") for port in (source, current, target)}
        participants = {relevant, *owners.values()}
        state["devices"] = {device: snapshot for device, snapshot in after["devices"].items()
                            if device in participants}
        if source != current:
            moved_devices = {relevant, owners[source], owners[current]}
    if "job" in out:
        job = session.job(out["job"])
        historical_read = request is not None and request.command == "result" and _failed_absorbance_read(session, job)
        state["job"] = visibility.public_job(job, include_plate_id=historical_read)
    effects = {}
    if before is not None:
        for key in ("plate", "inventory", "plates"):
            if key in after and after[key] != before[key]:
                effects[key] = after[key]
        if "devices" in state:
            changed_devices = {
                device: snapshot for device, snapshot in state["devices"].items()
                if device in moved_devices
                or any(value != before["devices"][device][field]
                       for field, value in snapshot.items() if field != "time_s")
            }
            if changed_devices:
                effects["devices"] = changed_devices
            if relevant in changed_devices:
                effects["device"] = changed_devices[relevant]
        elif relevant in after["devices"] and after["devices"][relevant] != before["devices"][relevant]:
            effects["device"] = after["devices"][relevant]
        if time_before != session.exact_time():
            effects["time_s"] = after["time_s"]
            job = session.job(out["job"]) if "job" in out else None
            # 部分效果字段由动作登记声明：振荡 shaken_s，孵育 incubated_s，离心 spun_s。
            field = job.spec.partial if job is not None and job.spec is not None else None
            if field is not None and out.get("action") == job.action:
                partial = visibility.public_result(job)
                if field in partial:
                    effects[field] = partial[field]
    if "elapsed_s" in synchronous_effects:
        elapsed = session.elapsed_since(time_before)
        if elapsed is not None:
            effects["elapsed_s"] = elapsed
    if "port" in synchronous_effects:
        effects["port"] = effect_port
    return state, effects


def _log_receipt(session, payload, code, error, stack, request, interface, *, in_batch, delivered=True):
    fields = {key: payload[key] for key in _LOG_FIELDS if key in payload}
    if "action" in payload:
        fields["device_action"] = payload["action"]
    if "result" in payload:
        fields["result"] = payload["result"]
    if "budget_delta" in payload or in_batch:
        delta = {} if in_batch or request["command"] == "batch" else payload["budget_delta"]
        fields.update(budget_delta=log_budget(delta), budget_remaining=log_budget(session.remaining()))
    if error is not None:
        fields["error_class"] = payload["error"]["class"]
        fields.update({key: payload["error"][key] for key in ("error_id", "parameter", "fix")
                       if payload["error"][key] is not None})
        if code == EXIT_INTERNAL_ERROR and stack is not None:
            fields["error_stack"] = stack
        if isinstance(error, SessionSealed):
            fields["rejected_after_seal"] = True
    return session.log.append("receipt", time_s=session.time_s, interface=interface, request_seq=request["seq"],
                              request_id=request["request_id"], ok=payload["ok"], exit_code=code,
                              hidden_state=session.evaluator_state() | _reply_evidence(payload, delivered), **fields)


def _execute_batch(session, frames, outer, interface, caller):
    already_completed = {job.handle for job in session.jobs.values() if job.status == "completed"}
    items = []
    cancelled_releases = set()
    first_error = None
    stop_state = None
    for index, (envelope, request) in enumerate(frames, 1):
        request_id = envelope.request_id or f"req-child-{outer['seq']}-{index}"
        item = {"index": index, "command": request.command, "request_id": request_id}
        if first_error is not None:
            item.update(status="not_run", state_after=stop_state)
        else:
            reply, error = _dispatch(session, envelope, request, interface, caller, request_id,
                                     batch_receive_seq=outer["receive_seq"])
            data = reply.to_dict()
            item.update(status="ok" if reply.ok else "failed", receipt=data)
            if reply.ok and request.command == "cancel" and (job := _cancel_release_job(session, data)) is not None:
                cancelled_releases.add(job.handle)
            if not reply.ok:
                first_error = error
                stop_state = session.public_snapshot()
                item["state_after"] = stop_state
        items.append(item)

    ready = sorted((job for job in session.jobs.values() if job.released_seq is None and job.progress_count != 0 and (
        job.handle in cancelled_releases
        or (job.measurement and job.status == "completed" and job.handle not in already_completed)
    )), key=lambda job: job.ended_at)
    return {"receive_seq": outer["receive_seq"], "items": items, "releases": []}, first_error, ready


def _log_batch(session, outer, interface, items, budget_delta):
    fields = []
    for item in items:
        row = {key: item[key] for key in ("index", "command", "request_id", "status")}
        if item["status"] == "failed":
            problem = item["receipt"]["error"]
            row["error_class"] = problem["class"]
            if problem["error_id"] is not None:
                row["error_id"] = problem["error_id"]
        fields.append(row)
    session.log.append("batch", time_s=session.time_s, interface=interface, receive_seq=outer["receive_seq"],
                       batch_text=outer["batch_text"], batch_sha256=outer["batch_sha256"], items=fields,
                       budget_delta=log_budget(budget_delta), budget_remaining=log_budget(session.remaining()))


def _dispatch(session, envelope, request, interface, caller, request_id, *, frames=None, batch_receive_seq=None,
              received_seq=None, error=None, stack=None, publish=None):
    command = envelope.command
    batch_result = batch_receive_seq is not None and command == "result"
    cache_key = (caller, envelope.request_id) if envelope.request_id is not None and not batch_result else None
    identity = request.canonical if request is not None else canonical_json(envelope.tokens)
    original = session.request_cache.get(cache_key) if cache_key is not None else None
    # The outer request owns the lock until the cache entry is complete. Only a
    # child of that same batch can encounter an in-progress entry.
    if original is not None and not isinstance(error, SessionSealed):
        if identity == original.identity and original.reply is not None and envelope.error is None:
            return _replay(session, original, envelope, request_id, interface, caller, batch_receive_seq,
                           received_seq, publish), original.error
        error = ValidationError("request_id", "Request ID already belongs to another request",
                                "use the original content or supply a new request ID")
    record = _log_request(session, envelope, request, request_id, interface, caller,
                          batch_receive_seq=batch_receive_seq, received_seq=received_seq)
    cached = None
    if cache_key is not None and original is None and not isinstance(error, SessionSealed) and envelope.error is None:
        cached = _RequestRecord(identity, record)
        session.request_cache[cache_key] = cached

    out = {"request_id": request_id}
    before = dict(session.spent)
    time_before = session.exact_time()
    public_before = None
    synchronous_effects = set()
    batch_jobs = None
    release_job = None
    try:
        if error is None and request is not None:
            _public_parameters(session, request)
            if command == "batch":
                public_before = _public_batch_parameters(session, frames, caller, envelope.request_id, out)
            elif command in _MUTATIONS:
                public_before = session.public_snapshot()
            _reject_pending_transfer_conflict(session, request, out)
            batch_exempt = _is_batch_exempt_query(session, request)
            if batch_receive_seq is None and command in _BATCH_CHARGED and not batch_exempt:
                session.admit_batch()
            if command == "batch":
                out["result"], error, batch_jobs = _execute_batch(session, frames, record, interface, caller)
            else:
                try:
                    out["result"] = _finish_request(session, request, interface, out, synchronous_effects,
                                                    batch_receive_seq=batch_receive_seq, request_seq=record["seq"])
                finally:
                    if command in _BATCH_CHARGED and not batch_exempt and not session.clock_overflow:
                        session.workcell.settle()
                if command == "result":
                    job = session.job(out["job"])
                    if job.measurement and job.released_seq is None and job.progress_count != 0:
                        release_job = job
                elif command == "cancel" and batch_receive_seq is None:
                    release_job = _cancel_release_job(session, out)
                if release_job is not None:
                    out.pop("result")
    except Exception as exc:
        error, stack = exc, format_exc()
    if session.exact_time() != time_before:
        session.spent["time_s"] = session.time_s
    out.update(ok=error is None, time_s=session.time_s)
    if command in _BATCH_CHARGED:
        out.update(budget_delta=_budget_delta(session, before, time_before), budget_remaining=session.remaining())
    code = EXIT_OK
    if error is not None:
        code, out["error"] = error_payload(error)
        out["state_after"], out["side_effects"] = _failure_state(session, error, request, out, public_before, time_before, synchronous_effects)
        if command != "batch":
            out.pop("result", None)
    release_jobs = (release_job,) if release_job is not None else tuple(batch_jobs or ())
    with session.log.publication():
        reply, delivered = _publish_reply(session, out, code, interface, release_jobs, batch=batch_jobs is not None, publish=publish)
        if batch_jobs is not None:
            _log_batch(session, record, interface, out["result"]["items"], out["budget_delta"])
        payload = reply.to_dict()
        receipt_record = _log_receipt(session, payload, code, error, stack, record, interface, in_batch=batch_receive_seq is not None, delivered=delivered)
        if command == "submit" and payload["ok"]:
            session.close(reason="submitted", interface=interface)
        elif session.clock_overflow and batch_receive_seq is None:
            session.close(reason="budget_exhausted", interface=interface)
        if cached is not None:
            cached.reply, cached.receipt = reply, receipt_record
            if not delivered:
                # Keep the snapshot of a running measurement stable across a transport retry.
                cached.pending_releases = tuple(replace(job) if job.progress_count is not None else job for job in release_jobs)
            if error is not None:
                cached.error = error.with_traceback(None)
        return reply, error


def _dry_run(session, envelope, caller):
    if getattr(session, "world_backend", "legacy") == "unified":
        from .unified_routing import dry_run_unified
        return dry_run_unified(session, envelope, caller)
    from .dryrun import simulate

    raw = (envelope.batch_text or "").encode("utf-8", "backslashreplace")
    snapshot = None
    output = {"request_id": envelope.request_id or f"dry-{sha256(raw).hexdigest()[:12]}", "time_s": session.time_s}
    try:
        snapshot = session.public_snapshot(include_command_specs=True)
        catalog = snapshot.pop("command_specs")
        if snapshot["sealed"]:
            raise SessionSealed()
        request = _request(None, envelope, catalog=catalog)
        key = (caller, envelope.request_id)
        text = request.arguments["text"]
        if envelope.request_id is not None:
            previous = session.dry_request_ids.get(key)
            if previous is not None and previous != text:
                _invalid("request_id", "Request ID already belongs to another request", "use the original content or supply a new request ID")
            session.dry_request_ids[key] = text
        parsed = _batch_lines(None, text, catalog=catalog)
        commands = _batch_commands(parsed)
        cached = _cached_batch_requests(session, caller)
        output["result"], error = simulate(
            snapshot, commands, catalog=catalog, cached=cached, outer_id=envelope.request_id,
            exact_time=session.exact_time(), native_time=session.workcell.time_s, time_limit=session.limits.get("time_s"),
            planned_times={job.handle: job.planned_at for job in session.jobs.values()}, explicit_access=session.access == "explicit",
            station_inputs=visibility.station_inputs(session), pending=visibility.pending_settlements(session),
            check_pending_transfer=_pending_transfer_check(session),
        )
    except Exception as exc:
        error = exc
    code = EXIT_OK
    output["ok"] = error is None
    if error is not None:
        code, output["error"] = error_payload(error)
        output["side_effects"] = {}
        if snapshot is None:
            snapshot = session.public_snapshot()
        output["state_after"] = {"sealed": True} if isinstance(error, SessionSealed) else snapshot
    return Receipt(visibility.public_receipt(output), code)


class Core:
    """共用命令核心。CLI 和 MCP 的来源只记录在评估方日志。"""

    @staticmethod
    def normalize(session, tokens: list[str]) -> Request:
        if getattr(session, "world_backend", "legacy") == "unified":
            from .unified_routing import normalize_unified
            return normalize_unified(session, tokens)
        with session.lock:
            return _request(session, _envelope(tokens))

    @staticmethod
    def execute(session, tokens: list[str], *, interface: Literal["cli", "mcp"], caller: str = "agent",
                received_seq: int | None = None, publish: Callable[[Receipt], bool | None] | None = None) -> Receipt:
        """Publish the receipt via its transport. A publisher can report an unconfirmed write with None."""
        if getattr(session, "world_backend", "legacy") == "unified":
            from .unified_routing import execute_unified
            return execute_unified(session, tokens, interface=interface, caller=caller, received_seq=received_seq, publish=publish)
        if interface not in ("cli", "mcp"):
            raise ValueError("interface must be cli or mcp")
        if not isinstance(caller, str) or not caller:
            raise ValueError("caller must be a nonempty string")
        caller.encode("utf-8")
        envelope = _envelope(tokens)
        if not envelope.dry_run and received_seq is None:
            received_seq = session.log.reserve_request(session.time_s)
        with session.lock:
            if envelope.dry_run:
                reply = _dry_run(session, envelope, caller)
                if publish is not None:
                    publish(reply)
                return reply
            session.open_log(interface)
            session.request_count += 1
            request_id = envelope.request_id or f"req-auto-{session.request_count}"
            request, frames, error, stack = None, None, None, None
            try:
                if session.sealed:
                    raise SessionSealed()
                request = _request(session, envelope)
                if request.command == "batch":
                    frames = _batch_lines(session, request.arguments["text"])
            except Exception as exc:
                error, stack = exc, format_exc()
            return _dispatch(session, envelope, request, interface, caller, request_id, frames=frames, received_seq=received_seq, error=error, stack=stack, publish=publish)[0]
