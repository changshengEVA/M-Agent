"""Real API acceptance: inputs and observation barriers, never scripted decisions."""
import asyncio
import hashlib
import json
from pathlib import Path
import re
import time
from .contracts.data import Accepted, StopOptions
from .real_config import RealConfig
from .real_runtime import DEMO_INSTRUCTIONS, RealRuntime
from .contracts.validation import to_data
from .control.dataflow import material_id


ARCHIVE = '资料归档，仅保存供以后参考，不创建任务也不生成文件：星河产品发布会的历史要求：来宾中有轮椅使用者，场地必须有无台阶入口和电梯；对外通知不得包含未获确认的赞助商名称；主持开场后安排产品演示，再进行问答。历史资料编号 event-access-policy。'
BRIEF = '请筹备星河产品发布会，分别跟踪「现场筹备方案」和「对外邀请通知」两项事务。暂定30人，但日期与地点尚未确认。先理解资料并记下这两项工作的目标、缺失条件和关联证据；现在不要生成任何文件，等待我提供最终信息。'
CONFIRM = '最终信息已确认：星河产品发布会改为50人，2026年10月18日14:00在云杉中心二楼多功能厅举行；该中心有电梯和无台阶入口。这一条变更同时影响先前两项事务，请更新原事务而非另建。结合自动浮现的历史要求，真正生成且仅生成一个合并Markdown文件「星河发布会执行简报」，内含现场流程、无障碍安排及可直接使用的邀请通知，写出日期、时间、场地、人数和历史资料来源；不要写任何未经确认的赞助商。文件真实生成并核对后再结束两项事务。'


async def wait_until(runtime, predicate, label, *, timeout=300, on_tick=None):
    deadline = time.monotonic() + timeout
    while True:
        if runtime.center.fault:
            raise AssertionError('center fault: ' + runtime.center.fault)
        if on_tick:
            on_tick()
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError('Timed out waiting for ' + label)
        # Poll a real predicate; this is not an execution delay or a race barrier.
        await asyncio.sleep(.1)


def idle(runtime):
    center = runtime.center
    return (center.scheduler.current_run is None and not center.workspace.pending_entries(64)
            and all(f.status in center.terminal_flows for f in center.workspace.flows.values()))


def content_requirements(content):
    """Check concrete delivery facts while allowing common readable formats.

    These checks are deliberately reported as facts about this artifact, not as
    a general assessment of language-model understanding or writing quality.
    """
    text = re.sub(r'[*_`]', '', content)
    patterns = {
        'full_date': r'(?:2026\s*[年./-]\s*10\s*[月./-]\s*18\s*日?|二[〇零]二六年十月十八日)',
        'start_time': r'(?:14\s*[:：]\s*00|14\s*[点时](?:整)?|下午\s*[2二两]\s*[点时](?:整)?)',
        'fifty_attendees': r'(?:(?:50|五十)\s*[人名位]|人数\s*(?:为|[:：|])\s*(?:50|五十))',
        'venue': r'云杉中心',
        'second_floor': r'(?:二[楼层]|2\s*[楼层]|2\s*F)',
        'multipurpose_hall': r'多功能厅',
        'step_free_access': r'(?:无台阶|无阶梯|零台阶|无需(?:经过|跨越)?台阶)',
        'lift_access': r'(?:电梯|升降梯)',
        'invitation': r'(?:邀请|诚邀|敬邀)',
        'ordered_program': r'(?:主持|开场).*?(?:产品(?:演示|展示)|演示环节).*?(?:问答|答疑|Q\s*&\s*A)',
        'historical_source': r'event-access-policy',
    }
    facts = {name: bool(re.search(pattern, text, re.IGNORECASE | re.DOTALL)) for name, pattern in patterns.items()}
    sponsor_lines = [line for line in text.splitlines() if '赞助' in line]
    facts['no_positive_unconfirmed_sponsor_statement'] = all(
        re.search(r'(?:不|未|无|勿|禁止|避免)', line) for line in sponsor_lines)
    return facts, sponsor_lines


async def run_scenario(output='artifacts/real-validation/scenario'):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    # Retain the original document-delivery scenario's explicit application
    # policy. The chat frontend uses CHAT_INSTRUCTIONS and has its own broader
    # acceptance, including actual conversation and file-work capabilities.
    runtime = RealRuntime(RealConfig.load(), output / 'files', with_subject=False,
                          instructions=DEMO_INSTRUCTIONS)
    checks = []
    milestones = []
    frames_during_calls = set()
    started = time.time()
    heartbeat_at = time.monotonic()
    boundary_evidence = []
    accepted_inputs = {}
    original_emit = runtime.center.emit

    def observe_boundary(event, *refs, details=''):
        original_emit(event, *refs, details=details)
        if event in ('action_prepared', 'dispatch', 'checkpoint', 'run_committed'):
            # Read-only audit at the actual production boundary; no state writes.
            boundary_evidence.append({'sequence': runtime.center.trace[-1].sequence, 'event': event,
                'refs': list(refs), 'reservations': to_data(tuple(runtime.center.workspace.reservations.values())),
                'affairs': to_data(tuple(runtime.center.workspace.affairs.values()))})

    runtime.center.emit = observe_boundary

    def check(name, passed, evidence):
        checks.append({'name': name, 'passed': bool(passed), 'evidence': evidence})
        if not passed:
            raise AssertionError(name + ': ' + str(evidence))

    def submit_input(input_id, text):
        reply = runtime.input(text, input_id=input_id)
        check(input_id + '_accepted', isinstance(reply.subsystem_reply, Accepted), to_data(reply))
        receipt = reply.subsystem_reply.receipt
        accepted_inputs[input_id] = receipt, text

    def received_input(input_id):
        receipt, text = accepted_inputs[input_id]
        entries = [e for e in runtime.center.workspace.inbox.values()
                   if e.report and e.report.kind == 'input.received'
                   and e.report.request_id == input_id]
        check(input_id + '_unique_reliable_identity', len(entries) == 1 and
              receipt.request_ref.request_id == input_id and receipt.input_id == input_id and
              entries[0].report.report_id == receipt.report_id and
              entries[0].report.subsystem_id == receipt.request_ref.subsystem_id and
              entries[0].report.instance_id == receipt.request_ref.instance_id and
              entries[0].report.payload.input.input_id == receipt.input_id and
              entries[0].report.payload.input.text == text,
              {'receipt': to_data(receipt), 'entries': [e.entry_id for e in entries]})
        return entries[0]

    def observe():
        nonlocal heartbeat_at
        if runtime.chat.active or runtime.embedding.active:
            frames_during_calls.add(runtime.center.kernel.frame_number)
        if time.monotonic() - heartbeat_at >= 15:
            heartbeat_at = time.monotonic()
            snapshot = runtime.snapshot()
            (output / 'running-state.json').write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding='utf-8')
            (output / 'model-decisions.json').write_text(json.dumps([list(a.diagnostics) for a in runtime.adapters], ensure_ascii=False, indent=2), encoding='utf-8')
            print('progress', json.dumps(snapshot['status']), 'llm_calls', runtime.chat.calls, flush=True)

    def milestone(name):
        snap = runtime.snapshot()
        path = output / (name + '.json')
        path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding='utf-8')
        milestones.append({'name': name, 'elapsed_s': round(time.time() - started, 2), 'evidence': str(path)})
        print(name, json.dumps(snap['status'], ensure_ascii=False), flush=True)
        return snap

    error = None
    try:
        start = await runtime.center.start()
        check('real_assembly_started', start.phase == 'running', start.phase)
        check('no_simulated_execution', 'execution.speech' not in runtime.center.descriptors,
              list(runtime.center.descriptors))
        submit_input('scenario-archive', ARCHIVE)
        await wait_until(runtime, lambda: len(runtime.center.workspace.flows) == 2 and
                         all(f.status == 'succeeded' for f in runtime.center.workspace.flows.values()),
                         'automatic archive without subject', on_tick=observe)
        archive = milestone('01-autonomous-memory')
        check('automatic_ingest_and_retrieve_without_subject', len(archive['runs']) == 0 and
              {f['action'] for f in archive['flows']} == {'ingest', 'retrieve'}, archive['flows'])
        runtime.replace_reasoner()
        await wait_until(runtime, lambda: idle(runtime), 'archive internally processed', on_tick=observe)
        archive_entry = received_input('scenario-archive')
        check('archive_only_understanding', not runtime.center.workspace.affairs and not runtime.center.workspace.actions
              and not runtime.snapshot()['files'] and archive_entry.processed and archive_entry.acked
              and any(archive_entry.entry_id in a.evidence_ids and not a.affair_ids
                      for a in runtime.center.workspace.activities.values()),
              {'archive_entry': archive_entry.entry_id, 'activities': to_data(tuple(runtime.center.workspace.activities.values()))})
        milestone('01b-archive-understood')
        submit_input('scenario-brief', BRIEF)
        await wait_until(runtime, lambda: len(runtime.center.workspace.affairs) >= 2 and idle(runtime),
                         'two waiting affairs', on_tick=observe)
        first = milestone('02-understanding-without-output')
        original = {a['affair_id']: a['version'] for a in first['affairs']}
        check('two_waiting_affairs_no_output', len(original) == 2 and not first['files'] and
              all(a['status'] == 'waiting' and a['goal'] and a['understanding']
                  for a in first['affairs']), first['affairs'])
        archive_ref = archive_entry.report.ref
        brief_entry = received_input('scenario-brief')
        brief_ref = brief_entry.report.ref
        retrieval_flow = next(f for f in runtime.center.workspace.flows.values() if f.source_ref == brief_ref and f.action == 'retrieve')
        projected = runtime.center.entry_for(retrieval_flow.result_ref).projection
        check('real_semantic_memory_activation', projected.source_ref == brief_ref and projected.index_version >= 2 and
              any(i.material_id == material_id(archive_ref) for i in projected.items) and
              all(i.material_id != material_id(brief_ref) for i in projected.items), to_data(projected))
        old_adapter = runtime.center.runner.adapter
        new_adapter = runtime.replace_reasoner()
        check('fresh_adapter_same_independent_workspace', new_adapter is not old_adapter and
              len(runtime.center.workspace.affairs) == 2, list(original))
        submit_input('scenario-confirm', CONFIRM)
        await wait_until(runtime, lambda: bool(runtime.snapshot()['files']) and
              all(a.status == 'resolved' for a in runtime.center.workspace.affairs.values()) and idle(runtime),
              'real file and completed judgments', timeout=420, on_tick=observe)
        final = milestone('03-real-delivery')
        check('same_affairs_advanced_versions', {a['affair_id'] for a in final['affairs']} == set(original) and
              all(a['version'] > original[a['affair_id']] for a in final['affairs']), final['affairs'])
        confirm_entry = received_input('scenario-confirm')
        confirm_entries = [to_data(confirm_entry)]
        confirm_ids = {e['entry_id'] for e in confirm_entries}
        linked = {aid for e in final['evidence'] if e['entry_id'] in confirm_ids for aid in e['affair_ids']}
        check('one_input_affects_two_affairs', linked == set(original), list(linked))
        check('one_real_artifact', len(final['files']) == 1, final['files'])
        artifact = final['files'][0]
        artifact_path = Path(artifact['path']).resolve()
        artifact_root = (output / 'files').resolve()
        check('artifact_owned_output_path', artifact_path.is_relative_to(artifact_root)
              and artifact_path.parent == artifact_root and artifact_path.name == artifact['name']
              and artifact_path.is_file(), {'root': str(artifact_root), 'artifact': str(artifact_path)})
        content_bytes = artifact_path.read_bytes()
        content = content_bytes.decode('utf-8')
        check('artifact_bytes_and_hash', len(content_bytes) == artifact['bytes_written'] and
              hashlib.sha256(content_bytes).hexdigest() == artifact['sha256'], artifact)
        facts, sponsor_lines = content_requirements(content)
        check('real_model_content_requirements', all(facts.values()),
              {'facts': facts, 'missing': [name for name, passed in facts.items() if not passed],
               'sponsor_lines_for_review': sponsor_lines})
        actions = [a for a in final['actions'] if a['draft']['capability'] == 'artifact.publish']
        check('single_stable_artifact_action', len(actions) == 1, actions)
        requests = [r for r in runtime.center.workspace.requests.values() if r.action_id == actions[0]['action_id']]
        check('stable_action_and_single_dispatch', len(requests) == 1 and requests[0].dispatch_count == 1 and
              to_data(requests[0].request_ref) == actions[0]['request_ref'] and requests[0].result_ref is not None,
              to_data(tuple(requests)))
        action_id = actions[0]['action_id']
        request = requests[0]
        artifact_entry = runtime.center.entry_for(request.result_ref)
        artifact_report = artifact_entry.report
        check('artifact_execution_report_reconciled', artifact_entry.processed and artifact_entry.acked
              and request.status == 'terminal' and request.operation_ref is not None
              and artifact_report.operation_id == request.operation_ref.operation_id
              and artifact_report.request_id == request.request_ref.request_id
              and artifact_report.subsystem_id == request.request_ref.subsystem_id
              and artifact_report.instance_id == request.request_ref.instance_id
              and artifact_report.payload.outcome == 'succeeded'
              and artifact_report.payload.effects.published is True
              and artifact_report.payload.effects.output_stopped_confirmed is True
              and to_data(artifact_report.payload.value) == artifact
              and request.arguments.content.encode('utf-8') == content_bytes,
              {'entry_id': artifact_entry.entry_id, 'request': to_data(request),
               'report': to_data(artifact_report), 'processed': artifact_entry.processed, 'acked': artifact_entry.acked})
        basis_tokens = (artifact_entry.entry_id, artifact_report.report_id, artifact['artifact_id'],
                        artifact['sha256'], artifact['name'], request.request_ref.request_id, action_id)
        supported = {}
        for affair in runtime.center.workspace.affairs.values():
            linked_result = any(link.entry_id == artifact_entry.entry_id and affair.affair_id in link.affair_ids
                                for link in runtime.center.workspace.evidence_links.values())
            linked_activity = any(artifact_entry.entry_id in activity.evidence_ids and affair.affair_id in activity.affair_ids
                                  for activity in runtime.center.workspace.activities.values())
            explicit_basis = bool(affair.completion_basis and any(token in affair.completion_basis for token in basis_tokens))
            supported[affair.affair_id] = bool(affair.completion_basis) and (linked_result or linked_activity or explicit_basis)
        received_events = [event for event in runtime.center.trace
                           if event.event == 'received' and artifact_entry.entry_id in event.refs]
        resolved_boundaries = [boundary for boundary in boundary_evidence
                               if any(affair['status'] == 'resolved' and affair['affair_id'] in original
                                      for affair in boundary['affairs'])]
        check('affairs_resolved_after_actual_report_with_basis', all(supported.values())
              and set(supported) == set(original) and bool(received_events and resolved_boundaries)
              and all(boundary['sequence'] > received_events[0].sequence for boundary in resolved_boundaries),
              {'supported_affairs': supported, 'received_sequence': received_events[0].sequence if received_events else None,
               'resolved_sequences': [boundary['sequence'] for boundary in resolved_boundaries]})
        prepared = [e for e in runtime.center.trace if e.event == 'action_prepared' and action_id in e.refs]
        action = next(a for a in runtime.center.workspace.actions.values() if a.action_id == action_id)
        run = runtime.center.workspace.runs[action.originating_run]
        checkpoints = [e for e in runtime.center.trace if e.event == 'checkpoint' and run.run_id in e.refs]
        dispatched = [e for e in runtime.center.trace if e.event == 'dispatch' and repr(action.request_ref) in e.refs]
        reserved = [b for b in boundary_evidence if b['event'] == 'dispatch' and repr(action.request_ref) in b['refs']]
        check('checkpoint_and_reservation_before_dispatch', bool(prepared and checkpoints and dispatched and reserved) and
              checkpoints[0].sequence < prepared[0].sequence < dispatched[0].sequence and
              any(r['request_ref'] == to_data(action.request_ref) and r['result_bytes'] > 0 for r in reserved[0]['reservations']),
              {'action_id': action_id, 'checkpoints': run.checkpoints, 'boundary': reserved})
        user_entries = [runtime.center.workspace.inbox[e.entry_id] for e in (archive_entry, brief_entry, confirm_entry)]
        check('input_receipt_ack_and_processing', len({e.entry_id for e in user_entries}) == 3
              and all(e.acked and e.processed for e in user_entries),
              [{'entry_id': e.entry_id, 'acked': e.acked, 'processed': e.processed} for e in user_entries])
        check('nonblocking_sampling_during_real_api', len(frames_during_calls) >= 3, len(frames_during_calls))
        check('all_automatic_flows_completed', len(final['flows']) == 6 and all(f['status'] == 'succeeded' for f in final['flows']), final['flows'])
        check('real_calls_not_substituted', runtime.chat.calls > 1 and runtime.embedding.calls >= 3,
              {'llm_calls': runtime.chat.calls, 'embedding_calls': runtime.embedding.calls})
    except Exception as exc:
        error = str(exc)
        print('SCENARIO FAILED:', error, flush=True)
    finally:
        try:
            milestone('last-state')
        except Exception as snapshot_error:
            error = error or 'snapshot_failed: ' + str(snapshot_error)
        finally:
            stop = await runtime.center.stop(StopOptions(15000, 'cancel'))
        checks.append({'name': 'clean_stop', 'passed': stop.phase == 'stopped', 'evidence': stop.phase})
        diagnostics = [list(getattr(a, 'diagnostics', ())) for a in runtime.adapters]
        (output / 'model-decisions.json').write_text(json.dumps(diagnostics, ensure_ascii=False, indent=2), encoding='utf-8')
        (output / 'dispatch-boundaries.json').write_text(json.dumps(boundary_evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    result = {'passed': error is None and all(c['passed'] for c in checks), 'error': error,
              'started': started, 'elapsed_s': round(time.time() - started, 2), 'checks': checks,
              'milestones': milestones, 'providers': runtime.config.public(),
              'external_limits': 'Actual LLM and embedding calls plus local files. No voice device, message sending, or general model-quality certification.'}
    (output / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result
