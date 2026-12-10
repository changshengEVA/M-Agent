"""Record a local monitor demo through real sampling and workspace service calls.

No LLM, network provider, or external recipient is involved. The scripted inputs
and transaction sequence are deterministic; identities and sample durations are
the values produced by this local runtime. History is never constructed by hand.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from m_agent.clock import ManualClock
from m_agent.contracts.control import CenterConfig
from m_agent.contracts.data import Accepted, InputSource, Registered, StopOptions, UserTextInput
from m_agent.contracts.interfaces import HostContext
from m_agent.contracts.subject import SubjectRunResult
from m_agent.contracts.workspace import ActivityRecord, AffairWrite, RunBudget, RunTrigger, WorkspacePatch
from m_agent.control.center import ControlCenter
from m_agent.control.monitoring import public
from m_agent.control.subject_services import SubjectServices
from m_agent.registry import SubsystemRegistry
from m_agent.subsystems.perception.user_text import UserTextSubsystem


LABEL = '本地演示 · 实际采样与事务提交'


async def record():
    clock = ManualClock(datetime(2026, 9, 13, 1, 0, tzinfo=timezone.utc))
    registry = SubsystemRegistry()
    # Idle sources make a small later update visibly smaller than the first
    # material input batch. These are ordinary registered local subsystems.
    source_names = ('user_text', 'schedule', 'materials', 'participants', 'venue', 'approval', 'delivery')
    for name in source_names:
        registered = registry.register_perception(UserTextSubsystem('perception.' + name))
        assert isinstance(registered, Registered), registered
    center = ControlCenter(registry,
        {desc.subsystem_id: HostContext(clock=clock) for desc in registry.list_descriptors()},
        config=CenterConfig(auto_pump=False, rules=(), run_timeout_ms=240000), clock=clock)
    started = await center.start()
    assert started.phase == 'running', started
    services = None
    input_number = 0
    activity_number = 0

    async def inputs(*texts):
        nonlocal input_number
        request_ids = []
        for text in texts:
            input_number += 1
            identity = 'demo-input-' + str(input_number)
            reply = center.gateway.accept_text('perception.user_text', UserTextInput(
                identity, text, InputSource('local-demo', 'monitor-design-review')))
            assert isinstance(reply.subsystem_reply, Accepted), reply
            request_ids.append(identity)
        clock.advance(.25)
        observed = await center.collect_once()
        entries = []
        for item in observed.perception_items:
            report = item.content
            if getattr(report, 'request_id', None) in request_ids:
                entry = center.receive(report)
                assert entry is not None
                entries.append(entry.entry_id)
        assert len(entries) == len(texts)
        return tuple(entries)

    def begin(entry_ids):
        nonlocal services
        first = center.workspace.inbox[entry_ids[0]]
        run = center.workspace.claim_run(entry_ids,
            RunBudget(clock.monotonic() + 240), RunTrigger(first.chain_id, 'entries', entry_ids))
        assert run is not None
        services = SubjectServices(center, run)
        center.emit('run_claimed', run.run_id, *entry_ids)

    def finish():
        nonlocal services
        run = center.workspace.runs[services.run_id]
        result = SubjectRunResult(processed_entry_ids=run.assigned_entries)
        center.workspace.commit_run(run.run_id, run.lease, result)
        center.emit('run_committed', run.run_id, details='settled')
        center.workspace.finish_run(run.run_id)
        center.emit('run_exited', run.run_id)
        services = None

    def save(writes, entry_ids, summary):
        nonlocal activity_number
        activity_number += 1
        services.save_workspace(WorkspacePatch(affairs=tuple(writes), activities=(ActivityRecord(
            'demo-activity-' + str(activity_number), services.run_id,
            tuple(write.affair_id for write in writes), entry_ids, summary),)))

    async def receipt_sample():
        clock.advance(.25)
        return await center.collect_once()

    try:
        # Steps 1–2: consecutive advances of the same affair from the same frame.
        entries = await inputs('请安排项目复盘会议，日期稍后确认。', '复盘需要议程材料和最终参会名单。')
        begin(entries)
        save((AffairWrite('meeting', '项目复盘会议', '需要协调日期、材料与参会名单。',
                          goal='日期、材料、名单全部确认，具备召开条件'),), entries,
             '创建会议事务，明确需要核实的三个条件。')
        save((AffairWrite('meeting', '项目复盘会议', '召开条件已明确，目前等待日期确认。',
                          goal='日期、材料、名单全部确认，具备召开条件', status='waiting',
                          concerns=('等待日期确认', '材料和名单待落实'), expected_version=1),), entries,
             '登记等待条件；这一推进仍由同一帧中的原始要求支持。')
        finish()
        await receipt_sample()

        # Steps 3–4: one commit advances a meeting and creates its material affair.
        entries = await inputs('复盘时间确定为本周五 15:00。', '请准备复盘议程，同时确认所有参会人员。')
        begin(entries)
        save((AffairWrite('meeting', '项目复盘会议', '日期已确认：本周五 15:00。材料和名单尚未完成。',
                          goal='日期、材料、名单全部确认，具备召开条件', concerns=('待材料定稿', '待名单确认'),
                          expected_version=2),
              AffairWrite('materials', '复盘材料准备', '围绕项目复盘准备议程材料。',
                          goal='复盘议程通过审阅并定稿')), entries,
             '落实会议日期，并在同一次提交中创建材料准备事务。')
        save((AffairWrite('participants', '参会名单确认', '参会人员仍待确认，需要形成最终名单。',
                          goal='所有必要参会人员均已确认', status='waiting', concerns=('等待参会确认',)),), entries,
             '创建名单事务，保留原始输入作为依据。')
        await receipt_sample()

        # Step 5: the active subject explicitly reads the newly sampled frame.
        entries = await inputs('复盘议程包含进展、问题和下一步计划三部分。', '业务负责人暂时无法确认参会，需要等待回复。')
        services.append_assignment(entries)
        services.read_pss()
        save((AffairWrite('materials', '复盘材料准备', '议程已整理为进展、问题、下一步计划，待审阅。',
                          goal='复盘议程通过审阅并定稿', status='waiting', concerns=('等待材料审阅',),
                          expected_version=1),), entries,
             '根据新一帧补全议程结构，进入等待审阅阶段。')
        finish()
        await receipt_sample()

        # Step 6: a small actual PSS change, followed by a multi-affair commit.
        entries = await inputs('议程材料已审阅通过，可以定稿。')
        begin(entries)
        save((AffairWrite('materials', '复盘材料准备', '三部分议程已通过审阅并定稿。',
                          goal='复盘议程通过审阅并定稿', status='resolved', completion_basis='收到材料审阅通过的明确反馈。',
                          expected_version=2),
              AffairWrite('meeting', '项目复盘会议', '日期和材料已确认，仍等待最终参会名单。',
                          goal='日期、材料、名单全部确认，具备召开条件', status='waiting',
                          concerns=('等待最终参会名单',), expected_version=3)), entries,
             '材料事务达成目标，并同步更新会议的剩余条件。')
        await receipt_sample()

        # Step 7: close the remaining two affairs on explicit new evidence.
        entries = await inputs('最终名单已确认，业务负责人及其他必要参会人员均可参加。')
        services.append_assignment(entries)
        services.read_pss()
        save((AffairWrite('participants', '参会名单确认', '业务负责人及其他必要参会人员均已确认。',
                          goal='所有必要参会人员均已确认', status='resolved',
                          completion_basis='收到所有必要人员可参加的最终名单反馈。', expected_version=1),
              AffairWrite('meeting', '项目复盘会议', '周五 15:00；议程已定稿；必要参会人员全部确认。',
                          goal='日期、材料、名单全部确认，具备召开条件', status='resolved',
                          completion_basis='日期、材料和名单三个条件均已由已保存证据确认。', expected_version=4)), entries,
             '确认最终名单，判断会议准备目标达成。')
        finish()
        await receipt_sample()

        # Three genuine identical samples demonstrate suppression on the event axis.
        for _ in range(3):
            clock.advance(.25)
            await center.collect_once()

        ws = center.workspace
        monitor = center.monitor.snapshot()
        assert len(monitor['advances']) == 7
        assert len(ws.affairs) == 3
        assert monitor['unchanged_count'] >= 3
        assert any(not f['baseline'] and 0 < f['score'] <= 10 for f in monitor['frames'])
        assert any(not f['baseline'] and f['score'] > 10 for f in monitor['frames'])
        assert all(a['frame_ids'] for step in monitor['advances'] for a in step['affairs'])
        state = {'mode': 'demo', 'runtime_instance_id': 'local-monitor-demo',
                 'monitor_snapshot': {'label': LABEL, 'source': 'scripts/record_monitor_demo.py',
                                      'synthetic_inputs': True, 'real_sampling_and_commits': True},
                 'providers': {}, 'status': center.get_status(), 'monitor': monitor,
                 'pss': public(center.get_latest_pss()), 'trace': public(center.trace),
                 'affairs': public(tuple(ws.affairs.values())), 'activities': public(tuple(ws.activities.values())),
                 'inbox': public(tuple(ws.inbox.values())), 'runs': public(tuple(ws.runs.values())),
                 'requests': public(tuple(ws.requests.values())), 'evidence': public(tuple(ws.evidence_links.values())),
                 'actions': [], 'flows': [], 'continuations': [], 'model_decisions': [],
                 'capacity': public(dict(ws.capacity_usage())), 'files': [], 'apis': {},
                 'demo_description': '脚本输入驱动本地真实采样与工作空间提交；不包含模型推理或外部通信。'}
        return state
    finally:
        if services is not None:
            center.workspace.release_run(services.run_id, 'demo_cleanup')
            center.workspace.finish_run(services.run_id)
        stopping = asyncio.create_task(center.stop(StopOptions(5000, 'cancel')))
        for _ in range(100):
            if stopping.done():
                break
            clock.advance(.1)
            await center.tick()
            await asyncio.sleep(0)
        if not stopping.done():
            stopping.cancel()
        await asyncio.gather(stopping, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='artifacts/monitor-events/demo-state.json')
    args = parser.parse_args()
    destination = (ROOT / args.output).resolve()
    destination.relative_to(ROOT)
    state = asyncio.run(record())
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    monitor = state['monitor']
    print(json.dumps({'output': str(destination), 'label': LABEL,
                      'changed_events': sum(not f['baseline'] for f in monitor['frames']),
                      'advances': len(monitor['advances']), 'affairs': len(state['affairs']),
                      'unchanged_samples': monitor['unchanged_count']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
