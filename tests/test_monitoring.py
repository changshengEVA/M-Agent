"""The monitor records actual adjacent samples and successful workspace commits."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

from m_agent.contracts.control import PSSFrame, PSSItem, SourceObservation
from m_agent.contracts.data import (InputReceived, InputSource, SubsystemReport,
                                    SubsystemSnapshot, UserTextInput)
from m_agent.contracts.subject import SubjectRunResult
from m_agent.contracts.workspace import (ActivityRecord, AffairWrite, EvidenceLink,
    RunBudget, RunTrigger, WorkspaceError, WorkspacePatch)
from m_agent.control.monitoring import MonitorRecorder
from m_agent.control.scheduler import SubjectScheduler
from m_agent.control.subject_services import SubjectServices
from m_agent.workspace import WorkspaceStore
from integration_support import IntegratedHarness


NOW = datetime(2026, 9, 13, tzinfo=timezone.utc)


def item(identity='one', content='value', **changes):
    return replace(PSSItem('state', 'source', 'instance', identity, content, NOW), **changes)


def frame(number, items=None, sources=(), perception=()):
    return PSSFrame('pss-' + str(number), NOW + timedelta(seconds=number), float(number),
                    tuple(sources), tuple(perception), tuple(items if items is not None else (item(),)), (), ())


class MonitorFrameTests(unittest.TestCase):
    def test_initial_sample_is_baseline_not_an_invented_threshold_crossing(self):
        monitor = MonitorRecorder()
        monitor.observe(frame(1))
        record = monitor.snapshot()['frames'][0]
        self.assertTrue(record['baseline'])
        self.assertIsNone(record['score'])
        self.assertEqual(record['diff'], [])
        self.assertEqual(record['frame']['state_items'][0]['content'], 'value')

    def test_sampling_metadata_and_rotation_do_not_create_events(self):
        snapshot = SubsystemSnapshot(1, NOW, 'ready', True, None, 0, 0, (), {'value': 7})
        first = SourceObservation('one', 'i1', 'fresh', NOW, snapshot, sample_duration_ms=1)
        second = replace(first, subsystem_id='two', instance_id='i2')
        state = item('snapshot', snapshot)
        monitor = MonitorRecorder()
        monitor.observe(frame(1, (state,), (first, second)))
        next_snapshot = replace(snapshot, observed_at=NOW + timedelta(seconds=1), version=2)
        monitor.observe(frame(2, (replace(state, content=next_snapshot, observed_at=NOW + timedelta(seconds=1), version=2),),
            (replace(second, last_success_at=NOW + timedelta(seconds=1), sample_duration_ms=9, snapshot=next_snapshot),
             replace(first, last_success_at=NOW + timedelta(seconds=1), sample_duration_ms=8, snapshot=next_snapshot))))
        result = monitor.snapshot()
        self.assertEqual(len(result['frames']), 1)
        self.assertEqual(result['unchanged_count'], 1)
        self.assertEqual(result['sampled_count'], 2)

    def test_diff_is_against_immediately_previous_sample_not_previous_event(self):
        monitor = MonitorRecorder()
        monitor.observe(frame(1, (item('one', 'a'), item('two', 'b'))))
        previous_time = NOW + timedelta(seconds=2)
        monitor.observe(frame(2, (item('one', 'a', observed_at=previous_time), item('two', 'b'))))
        monitor.observe(frame(3, (item('one', 'c'), item('two', 'b'))))
        event = monitor.snapshot()['frames'][-1]
        self.assertEqual(event['previous_frame_id'], 'pss-2')
        self.assertEqual(event['score'], 50)
        self.assertEqual((event['changed_count'], event['total_count']), (1, 2))
        self.assertEqual(event['diff'][0]['kind'], 'modified')
        self.assertEqual(event['diff'][0]['before']['observed_at'], previous_time.isoformat())
        self.assertEqual(event['diff'][0]['after']['content'], 'c')

    def test_fresh_cached_sampling_mode_does_not_create_a_data_change_event(self):
        snapshot = SubsystemSnapshot(1, NOW, 'ready', True, None, 0, 0, (), {'value': 7})
        source = SourceObservation('one', 'instance', 'fresh', NOW, snapshot)
        monitor = MonitorRecorder()
        monitor.observe(frame(1, sources=(source,)))
        monitor.observe(frame(2, sources=(replace(source, state='cached'),)))
        monitor.observe(frame(3, sources=(replace(source, last_success_at=NOW + timedelta(seconds=2)),)))
        self.assertEqual(len(monitor.snapshot()['frames']), 1)
        self.assertEqual(monitor.unchanged_count, 2)
        # Becoming stale or unavailable remains visible even without a payload change.
        monitor.observe(frame(4, sources=(replace(source, state='cached', stale=True),)))
        event = monitor.snapshot()['frames'][-1]
        self.assertEqual(event['previous_frame_id'], 'pss-3')
        self.assertTrue(event['diff'][0]['after']['stale'])
        monitor.observe(frame(5, sources=(replace(source, state='unavailable', stale=True),)))
        self.assertEqual(monitor.snapshot()['frames'][-1]['diff'][0]['after']['state'], 'unavailable')

    def test_addition_removal_and_change_each_count_once_in_object_union(self):
        monitor = MonitorRecorder()
        monitor.observe(frame(1, (item('one', 'a'), item('two', 'b'))))
        monitor.observe(frame(2, (item('one', 'changed'), item('three', 'new'))))
        event = monitor.snapshot()['frames'][-1]
        self.assertEqual(event['score'], 100)
        self.assertEqual(event['changed_count'], 3)
        self.assertEqual(event['total_count'], 3)
        self.assertEqual({d['kind'] for d in event['diff']}, {'added', 'modified', 'removed'})

    def test_source_failures_staleness_receipt_and_ack_are_data_changes(self):
        observation = SourceObservation('one', 'instance', 'fresh', NOW, None)
        monitor = MonitorRecorder()
        monitor.observe(frame(1, sources=(observation,)))
        monitor.observe(frame(2, sources=(replace(observation, stale=True, error='offline'),)))
        self.assertEqual(monitor.snapshot()['frames'][-1]['diff'][0]['category'], 'source')
        monitor.observe(frame(3, (item(receipt_state='received', source_acked=True),),
                              sources=(replace(observation, stale=True, error='offline'),)))
        event = monitor.snapshot()['frames'][-1]
        self.assertEqual(event['score'], 50)
        self.assertTrue(event['diff'][0]['after']['source_acked'])

    def test_snapshot_does_not_expose_or_allow_mutation_of_retained_payloads(self):
        monitor = MonitorRecorder()
        monitor.observe(frame(1, (item(content={'nested': {'lease': 'private', 'api_key': 'private', 'data': 7}}),)))
        data = monitor.snapshot()
        payload = data['frames'][0]['frame']['state_items'][0]['content']['nested']
        self.assertEqual(payload, {'data': 7})
        payload['data'] = 8
        self.assertEqual(monitor.snapshot()['frames'][0]['frame']['state_items'][0]['content']['nested']['data'], 7)

    def test_frame_count_and_byte_capacity_are_bounded_including_comparison_state(self):
        monitor = MonitorRecorder(max_frames=3, max_advances=2, max_bytes=6000)
        for number in range(1, 50):
            monitor.observe(frame(number, (item(content=str(number) + 'x' * 900),)))
            snapshot = monitor.snapshot()
            self.assertLessEqual(len(snapshot['frames']), 3)
            self.assertLessEqual(snapshot['retention']['retained_bytes'], 6000)
        self.assertGreater(snapshot['retention']['dropped_frames'], 0)
        monitor.observe(frame(50, (item(content='x' * 20000),)))
        self.assertLessEqual(monitor.retained_bytes, 6000)
        monitor.observe(frame(51, (item(content='x' * 20000),)))
        self.assertEqual(monitor.unchanged_count, 1)


class MonitorSamplingTests(IntegratedHarness, unittest.IsolatedAsyncioTestCase):
    async def test_kernel_records_every_sample_without_monitor_http_reads(self):
        center, clock, _ = await self.new_center()
        initial_count = center.monitor.sampled_count
        observed_ids = []
        for index in range(3):
            self.submit('Changed data ' + str(index), 'monitor-input-' + str(index))
            clock.advance(.1)
            collected = await center.collect_once()
            observed_ids.append(collected.frame_id)
        snapshot = center.monitor.snapshot()  # First monitor read since submitting.
        self.assertEqual(snapshot['sampled_count'], initial_count + 3)
        self.assertTrue(set(observed_ids) <= {event['frame_id'] for event in snapshot['frames']})


class MonitorCommitTests(unittest.TestCase):
    def setUp(self):
        self.store = WorkspaceStore(monotonic=lambda: 0)
        self.report = SubsystemReport('input-1', 'source', 'instance', 1, 'input.received', NOW, 'request-1',
            InputReceived(UserTextInput('request-1', 'Arrange the meeting', InputSource('test', 'session')), NOW))
        self.entry = self.store.receive_report(self.report, NOW)
        self.run = self.store.claim_run((self.entry.entry_id,), RunBudget(100),
            RunTrigger('chain', 'entries', (self.entry.entry_id,)))
        self.monitor = MonitorRecorder(max_frames=1, max_advances=3)
        observation = PSSItem('perception', 'source', 'instance', self.report.report_id,
                               self.report, NOW, self.report.ref)
        self.latest = frame(1, perception=(observation,))
        self.monitor.observe(self.latest)
        self.center = SimpleNamespace(workspace=self.store, monitor=self.monitor,
                                      get_latest_pss=lambda: self.latest, emit=lambda *args, **kw: None)
        self.services = SubjectServices(self.center, self.run)

    def create(self):
        patch = WorkspacePatch(affairs=(AffairWrite('a', 'Meeting'), AffairWrite('b', 'Unrelated')),
            activities=(ActivityRecord('activity-a', self.run.run_id, ('a',), (self.entry.entry_id,), 'Created meeting'),))
        self.services.save_workspace(patch)

    def test_one_successful_commit_is_one_step_with_multiple_affairs_and_precise_evidence(self):
        self.create()
        record = self.monitor.snapshot()['advances'][0]
        self.assertEqual(record['step'], 1)
        self.assertEqual(len(record['affairs']), 2)
        self.assertEqual(record['read_frame_id'], 'pss-1')
        a, b = record['affairs']
        self.assertEqual(a['kind'], 'created')
        self.assertIsNone(a['before'])
        self.assertEqual(a['after']['version'], 1)
        self.assertEqual(a['frame_ids'], ['pss-1'])
        self.assertEqual(a['frame_link_semantics'], 'first_read_in_run_containing_evidence')
        self.assertEqual(a['trigger_frame_ids'], ['pss-1'])
        self.assertEqual(a['evidence_ids'], [self.entry.entry_id])
        self.assertEqual(b['frame_ids'], [])  # Run membership does not prove affair causation.

    def test_background_new_frame_does_not_become_read_frame_and_referenced_frame_survives(self):
        self.latest = replace(self.latest, frame_id='pss-2', state_items=(item(content='new data'),))
        self.monitor.observe(self.latest)
        self.create()
        snapshot = self.monitor.snapshot()
        self.assertEqual(snapshot['frames'][0]['frame_id'], 'pss-2')
        self.assertEqual(snapshot['advances'][0]['read_frame_id'], 'pss-1')
        self.assertIn('pss-1', snapshot['frame_refs'])
        self.assertTrue(snapshot['frame_refs']['pss-1']['baseline'])
        self.assertEqual(snapshot['frame_refs']['pss-1']['frame']['frame_id'], 'pss-1')

    def test_successive_commits_retain_each_original_before_after_and_read_identity(self):
        self.create()
        self.latest = replace(self.latest, frame_id='pss-2', state_items=(item(content='new data'),))
        self.monitor.observe(self.latest)
        self.services.read_pss()
        self.services.save_workspace(WorkspacePatch(affairs=(AffairWrite('a', 'Meeting', 'Date confirmed',
            status='waiting', expected_version=1),), evidence_links=(EvidenceLink('e-2', self.entry.entry_id, ('a',)),)))
        advances = self.monitor.snapshot()['advances']
        self.assertEqual([entry['step'] for entry in advances], [1, 2])
        self.assertEqual(advances[0]['affairs'][0]['after']['status'], 'open')
        next_affair = advances[1]['affairs'][0]
        self.assertEqual(next_affair['before']['version'], 1)
        self.assertEqual(next_affair['after']['version'], 2)
        self.assertEqual(next_affair['after']['status'], 'waiting')
        # A later read still contains the original evidence. It must not move
        # that evidence's first-observed association to the newer frame.
        self.assertEqual(next_affair['frame_ids'], ['pss-1'])
        self.assertEqual(advances[1]['read_frame_id'], 'pss-2')

    def test_repeated_read_before_creation_keeps_first_seen_evidence_frame(self):
        original = self.latest
        self.latest = replace(self.latest, frame_id='pss-2', state_items=(item(content='unrelated update'),))
        self.monitor.observe(self.latest)
        self.services.read_pss()
        self.create()
        snapshot = self.monitor.snapshot()
        record = snapshot['advances'][0]
        self.assertEqual(record['read_frame_id'], 'pss-2')
        self.assertEqual(record['frame_link_semantics'], 'first_read_in_run_containing_evidence')
        created, unrelated = record['affairs']
        self.assertEqual(created['frame_ids'], [original.frame_id])
        self.assertEqual(created['trigger_frame_ids'], [original.frame_id])
        self.assertEqual(unrelated['frame_ids'], [])
        self.assertEqual(snapshot['frame_refs'][original.frame_id]['frame']['frame_id'], original.frame_id)

    def test_unrelated_checkpoints_and_rejected_writes_do_not_consume_steps(self):
        self.services.save_workspace(WorkspacePatch(activities=(ActivityRecord('standalone', self.run.run_id),)))
        self.assertEqual(self.monitor.snapshot()['advances'], [])
        self.create()
        with self.assertRaises(WorkspaceError):
            self.services.save_workspace(WorkspacePatch(affairs=(AffairWrite('a', 'Invalid stale write'),)))
        self.assertEqual(self.monitor.snapshot()['advance_count'], 1)

    def test_activity_only_update_is_a_real_advance_with_unchanged_affair_state(self):
        self.create()
        self.services.save_workspace(WorkspacePatch(activities=(ActivityRecord(
            'activity-later', self.run.run_id, ('a',), (self.entry.entry_id,), 'Reviewed evidence'),)))
        record = self.monitor.snapshot()['advances'][-1]['affairs'][0]
        self.assertEqual(record['kind'], 'advanced')
        self.assertEqual(record['before'], record['after'])
        self.assertEqual(record['summary'], 'Reviewed evidence')

    def test_capacity_evicts_advances_with_their_frames_and_never_leaves_dangling_links(self):
        self.create()
        self.monitor.max_bytes = 14000
        for number in range(2, 22):
            self.latest = replace(self.latest, frame_id='pss-' + str(number),
                                  state_items=(item(content=str(number)),))
            self.monitor.observe(self.latest)
            self.services.read_pss()
            self.services.save_workspace(WorkspacePatch(activities=(ActivityRecord(
                'activity-' + str(number), self.run.run_id, ('a',), (self.entry.entry_id,), 'Next ' + str(number)),)))
            snapshot = self.monitor.snapshot()
            self.assertLessEqual(len(snapshot['advances']), 3)
            self.assertLessEqual(snapshot['retention']['retained_bytes'], 14000)
            available = {f['frame_id'] for f in snapshot['frames']} | set(snapshot['frame_refs'])
            for record in snapshot['advances']:
                self.assertTrue(set(record['frame_ids']) <= available)
                self.assertIn(record['read_frame_id'], available)
        self.assertGreater(snapshot['retention']['dropped_advances'], 0)

    def test_scheduler_final_result_patch_is_recorded_only_after_successful_commit(self):
        class Runner:
            async def run(inner, run_input, services):
                return SubjectRunResult(WorkspacePatch(affairs=(AffairWrite('final-affair', 'Final patch'),)),
                                        processed_entry_ids=(self.entry.entry_id,))
        self.center.runner = Runner()
        self.center.gateway = SimpleNamespace(waiters={})
        scheduler = SubjectScheduler(self.center)
        run_input = SimpleNamespace(run_id=self.run.run_id, lease=self.run.lease,
                                    assigned_entries=self.run.assigned_entries, trigger=self.run.trigger)
        asyncio.run(scheduler._run(run_input, self.services))
        record = self.monitor.snapshot()['advances'][0]
        self.assertEqual(record['commit_kind'], 'commit_run')
        self.assertEqual(record['affairs'][0]['affair_id'], 'final-affair')


if __name__ == '__main__':
    unittest.main()
