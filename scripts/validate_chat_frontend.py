"""Opt-in real chat/file/voice HTTP acceptance, never a browser or mock test.

Requires a fresh, already running real server. All state changes are ordinary
user HTTP actions. Model decisions, files, memory flows, execution and speech
remain owned by the production runtime. Existing evidence is never overwritten.
"""
from __future__ import annotations

import argparse
import base64
import csv
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from validate_real_web import Acceptance, AcceptanceError, AssetReferences, local_origin


SESSION = 'live-demo'
GREETING = '你好，请用一句中文回复“你好，已经可以开始文件工作了。”。现在不要创建事务、任务或文件。'
ARCHIVE = '''只记录这条资料，无需回复，不创建事务或文件。
资料标识 roster-policy-20260912：参会名单按“编号”唯一去重，保留最早出现的记录，删除全空行。
不得编造缺失的邮箱或无障碍需求。无障碍需求为空时，CSV 原字段保持空白，交付说明标明该人员“待确认”。
后续名单加工必须保留原始文件。确认活动日期后才能交付最终名单和说明；此前只检查资料并等待。'''
BRIEF = '''请根据附件和已记录的名单规则，建立并推进两项持续工作：“参会名单清理”和“名单交付说明”。
现在先用 CSV 检查能力实际检查附件，确认总行数、重复记录、全空行以及缺失的无障碍需求；两项工作都要留在工作空间。
活动名称是“星河资料工作会”，活动日期尚未确定。最终需要两个文件：清理后的 CSV 名单、Markdown 交付说明。
目前不允许生成任何输出文件，请将这两项事务设为等待，给我一条合并回复说明检查结果，并询问活动日期。
无障碍需求缺失并不阻碍名单交付，最终应如实保留空白、标明待确认。'''
CONFIRM = '''活动日期确认：2026-10-20。此条信息同时适用于已有的“参会名单清理”和“名单交付说明”，请继续原来的两项事务，不新建替代事务。
现在通过文件工作能力完成交付：先从原附件实际按“编号”去重并删除全空行，输出“参会名单-已清理.csv”；
再创建“交付说明.md”，包含活动名称、日期、实际有效人数、移除重复行和空行数量，以及缺失无障碍需求的人员和“待确认”说明，列出原始文件 ID 和资料标识 roster-policy-20260912。
不要编造缺失值。完成两份实际文件并核对执行结果后，才将两项文档事务标记达成；这不代表现实会务已经完成。
最后给我一条中文回复，附上两份实际文件供下载，不要只把路径写在正文中。'''
CSV_TEXT = ('编号,姓名,邮箱,无障碍需求\n'
            'P001,林晓,lin@example.test,需要无台阶入口\n'
            'P002,陈默,chen@example.test,无\n'
            'P001,林晓,lin@example.test,需要无台阶入口\n'
            ',,,\n'
            'P003,许清,xu@example.test,\n')
CSV_BYTES = CSV_TEXT.encode('utf-8')
INPUTS = {'greeting': GREETING, 'archive': ARCHIVE, 'brief': BRIEF, 'confirm': CONFIRM}
CHECKS = (
    'static_chat_and_monitor_assets', 'separate_monitor_document', 'fresh_real_runtime',
    'greeting_input_identity', 'greeting_reply_without_affair_or_file', 'reply_stored_before_client_ack',
    'client_ack_is_not_human_read', 'stable_input_retry_has_no_extra_effect', 'conflicting_input_rejected',
    'archive_input_identity', 'archive_silent_internal_understanding',
    'upload_actual_bytes_and_metadata', 'upload_retry_has_stable_file_identity',
    'brief_input_identity', 'two_waiting_affairs_without_output', 'real_csv_inspection_before_wait',
    'clarification_reply_asks_for_date', 'reasoner_replacement_preserves_workspace',
    'confirm_input_identity', 'same_two_affairs_resolved_with_new_versions', 'confirmation_links_both_affairs',
    'exactly_two_new_deliverables', 'download_bytes_match_execution_metadata',
    'clean_csv_has_exact_source_rows_and_preserved_missing_cell', 'markdown_contains_actual_delivery_facts',
    'original_upload_is_unchanged', 'one_transform_and_one_write_action', 'actual_transform_counts_and_sources',
    'prepare_reservation_and_checkpoint_precede_single_dispatch', 'resolution_follows_reliable_file_results',
    'final_reply_attaches_actual_files', 'all_assistant_messages_have_reliable_execution_reports',
    'no_replies_to_silent_archive_or_automatic_results', 'four_inputs_acked_and_processed',
    'eight_independent_memory_flows_succeeded', 'archive_material_really_resurfaced',
    'real_llm_and_embedding_calls', 'sampling_during_real_api_io', 'no_leaked_result_reservations',
)
VOICE_CHECKS = ('voice_dependencies_ready', 'real_tts_operation_and_audio', 'tts_retry_preserves_operation',
    'tts_audio_converted_to_real_pcm_wav', 'real_asr_roundtrip', 'voice_results_reliably_received',
    'voice_does_not_send_unconfirmed_transcript')


class ChatAcceptance(Acceptance):
    def __init__(self, url, output, timeout=360, *, voice=False):
        super().__init__(url, output, timeout)
        self.voice_enabled = voice
        self.required = CHECKS + (VOICE_CHECKS if voice else ())
        self.seen = {name: {} for name in ('messages', 'inbox', 'actions', 'flows', 'requests', 'execution_audit')}
        self.voice_operations = {}
        self.http_requests = []
        self.upload = None

    def check(self, name, passed, evidence):
        if name not in self.required or any(item['name'] == name for item in self.checks):
            raise AcceptanceError('Invalid or duplicate acceptance check: ' + name)
        super().check(name, passed, evidence)

    def request(self, route, *, payload=None, expected_status=200, expected_mime='application/json'):
        if not route.startswith('/') or route.startswith('//'):
            raise AcceptanceError('Expected a relative same-origin route')
        data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        headers = {'Accept': expected_mime}
        if data is not None:
            headers.update({'Origin': self.url, 'Content-Type': 'application/json'})
        req = Request(self.url + route, data=data, headers=headers, method='GET' if data is None else 'POST')
        try:
            try:
                response = self.opener.open(req, timeout=15)
            except HTTPError as exc:
                response = exc
            with response:
                status, mime = response.code, response.headers.get_content_type()
                body = response.read(self.max_response_bytes + 1)
                length, disposition = response.headers.get('Content-Length'), response.headers.get('Content-Disposition')
        except (URLError, TimeoutError, OSError) as exc:
            raise AcceptanceError(f'{req.method} {route}: {type(exc).__name__}; inspect actual state before retrying') from None
        meta = {'route': route, 'method': req.method, 'status': status, 'mime': mime, 'bytes': len(body),
                'sha256': hashlib.sha256(body).hexdigest(), 'content_disposition': disposition}
        if route != '/api/state':
            self.http_requests.append(meta)
        allowed_status = (expected_status,) if isinstance(expected_status, int) else tuple(expected_status)
        if status not in allowed_status or mime != expected_mime:
            raise AcceptanceError(f'{req.method} {route}: HTTP {status}, MIME {mime}; expected {allowed_status}, {expected_mime}; '
                                  + (body[:256].decode('utf-8', errors='replace') if mime == 'application/json' else ''))
        if not body or len(body) > self.max_response_bytes or not length or not length.isdecimal() or int(length) != len(body):
            raise AcceptanceError('Empty, oversized or incorrectly framed response: ' + route)
        if expected_mime == 'application/json':
            value = json.loads(body.decode('utf-8'))
            if not isinstance(value, dict):
                raise AcceptanceError('JSON response must be an object: ' + route)
            return value, meta
        return body, meta

    def observe(self):
        state = super().observe()
        keys = {'messages': 'message_id', 'inbox': 'entry_id', 'actions': 'action_id', 'flows': 'flow_id',
                'execution_audit': 'sequence'}
        for kind, key in keys.items():
            for item in state.get(kind, []):
                self.seen[kind][item[key]] = item
        for item in state.get('requests', []):
            self.seen['requests'][json.dumps(item['request_ref'], sort_keys=True)] = item
        if any(event.get('truncated') for event in state.get('execution_audit', [])):
            raise AcceptanceError('Execution audit truncated required evidence')
        return state

    def submit(self, name, text, file_ids=()):
        input_id = 'chat-acceptance-' + name
        body = {'text': text, 'input_id': input_id, 'session_id': SESSION, 'file_ids': list(file_ids)}
        reply, _ = self.request('/api/input', payload=body, expected_status=202)
        receipt = reply.get('subsystem_reply', {}).get('receipt')
        if not isinstance(receipt, dict) or receipt.get('input_id') != input_id:
            raise AcceptanceError('Input did not return its actual stable receipt: ' + name)
        self.receipts[name] = receipt, text
        self.save(name + '-input.json', {'request': body, 'reply': reply})
        return body, receipt

    def wait_stage(self, name, expected_flows):
        self.stage = name
        deadline = time.monotonic() + self.timeout
        while True:
            state = self.observe()
            entries = self.matching_inputs(name, state)
            if entries and len(state['flows']) == expected_flows and self.idle(state):
                return self.milestone(name, state)
            if time.monotonic() >= deadline:
                raise AcceptanceError(f'Timed out after {self.timeout}s at {name}; actual operations may still be running')
            time.sleep(.5)

    def input_identity(self, name, state):
        receipt, text = self.receipts[name]
        entries = self.matching_inputs(name, state)
        messages = [message for message in state['messages'] if message['message_id'] == receipt['input_id']]
        valid = len(entries) == len(messages) == 1
        if valid:
            report = entries[0]['content']
            actual = report['payload']['input']
            valid = (report['report_id'] == receipt['report_id'] and actual['input_id'] == receipt['input_id']
                and all(report[key] == receipt['request_ref'][key] for key in ('subsystem_id', 'instance_id', 'request_id'))
                and (actual['text'] == text if name != 'brief' else actual['text'].startswith(text) and self.upload['file_id'] in actual['text'])
                and messages[0]['role'] == 'user' and messages[0]['text'] == text and messages[0]['session_id'] == SESSION)
        self.check(name + '_input_identity', valid, {'receipt': receipt, 'entries': entries, 'messages': messages})
        return entries[0]

    @staticmethod
    def replies(state, input_id):
        return [message for message in state['messages'] if message['role'] == 'assistant' and message['in_reply_to'] == input_id]

    def reports_for(self, action, state):
        ref = action['request_ref']
        return [entry for entry in state['inbox'] if entry.get('content', {}).get('kind') in ('request.finished', 'operation.finished')
                and all(entry['content'].get(key) == ref[key] for key in ('subsystem_id', 'instance_id', 'request_id'))]

    def download(self, file, target):
        body, meta = self.request(file['download_url'], expected_mime=file['media_type'])
        (self.output / target).write_bytes(body)
        good = (len(body) == file['size_bytes'] and hashlib.sha256(body).hexdigest() == file['sha256']
                and bool(meta['content_disposition'] and meta['content_disposition'].startswith('attachment;')))
        return body, {'valid': good, 'file': file, 'http': meta}

    def run_steps(self):
        assets, documents = {}, {}
        for route, mime in (('/', 'text/html'), ('/monitor', 'text/html'),
                ('/static/app.js', 'text/javascript'), ('/static/style.css', 'text/css'),
                ('/static/monitor.js', 'text/javascript'), ('/static/monitor.css', 'text/css'),
                ('/static/recorder-worklet.js', 'text/javascript')):
            body, assets[route] = self.request(route, expected_mime=mime)
            if mime == 'text/html':
                parser = AssetReferences()
                parser.feed(body.decode('utf-8'))
                documents[route] = {'body_hash': assets[route]['sha256'], 'references': sorted(parser.references)}
        self.check('static_chat_and_monitor_assets', all(item['bytes'] > 0 for item in assets.values()), assets)
        self.check('separate_monitor_document', documents['/']['body_hash'] != documents['/monitor']['body_hash']
            and {'/static/app.js', '/static/style.css'} <= set(documents['/']['references'])
            and {'/static/monitor.js', '/static/monitor.css'} <= set(documents['/monitor']['references']), documents)
        initial = self.observe()
        self.check('fresh_real_runtime', all(not initial[k] for k in ('messages', 'files', 'affairs', 'actions', 'inbox', 'flows', 'runs'))
            and self.api_count(initial, 'llm') == self.api_count(initial, 'embedding') == 0, initial['status'])
        self.milestone('00-fresh', initial)
        self.save('scenario.json', {'inputs': INPUTS, 'csv': CSV_TEXT, 'session_id': SESSION, 'voice_requested': self.voice_enabled})
        (self.output / 'source.csv').write_bytes(CSV_BYTES)

        greeting_body, greeting_receipt = self.submit('greeting', GREETING)
        greeting = self.wait_stage('greeting', 2)
        self.input_identity('greeting', greeting)
        replies = self.replies(greeting, greeting_receipt['input_id'])
        self.check('greeting_reply_without_affair_or_file', len(replies) == 1 and '你好' in replies[0]['text']
            and '文件工作' in replies[0]['text'] and not greeting['affairs'] and not greeting['files'], replies)
        greeting_reply = replies[0]
        self.check('reply_stored_before_client_ack', greeting_reply['delivery'] == 'stored' and greeting_reply['received_at'] is None, greeting_reply)
        ack, _ = self.request('/api/messages/ack', payload={'message_ids': [greeting_reply['message_id']]})
        acked = self.observe()
        ack_message = next(message for message in acked['messages'] if message['message_id'] == greeting_reply['message_id'])
        self.check('client_ack_is_not_human_read', ack['meaning'] == 'client_received_not_human_read'
            and ack_message['delivery'] == 'client_received' and bool(ack_message['received_at']), {'reply': ack, 'message': ack_message})
        repeated, _ = self.request('/api/input', payload=greeting_body, expected_status=202)
        repeated_state = self.observe()
        self.check('stable_input_retry_has_no_extra_effect', repeated['subsystem_reply']['receipt'] == greeting_receipt
            and repeated_state['messages'] == acked['messages'] and len(repeated_state['flows']) == 2, repeated)
        conflict, conflict_meta = self.request('/api/input', payload={**greeting_body, 'text': '与原输入身份冲突'}, expected_status=409)
        self.check('conflicting_input_rejected', conflict.get('error') == 'id_conflict', {'reply': conflict, 'http': conflict_meta})

        self.submit('archive', ARCHIVE)
        archived = self.wait_stage('archive', 4)
        archive_entry = self.input_identity('archive', archived)
        self.check('archive_silent_internal_understanding', not archived['affairs'] and not archived['files']
            and not self.replies(archived, self.receipts['archive'][0]['input_id'])
            and any(archive_entry['entry_id'] in activity['evidence_ids'] and not activity['affair_ids'] for activity in archived['activities']),
            {'activities': archived['activities'], 'messages': archived['messages']})

        upload_body = {'name': '原始参会名单.csv', 'content_base64': base64.b64encode(CSV_BYTES).decode('ascii'), 'upload_id': 'chat-acceptance-upload'}
        self.upload, _ = self.request('/api/files', payload=upload_body, expected_status=201)
        original, upload_evidence = self.download(self.upload, 'downloaded-original-before.csv')
        self.check('upload_actual_bytes_and_metadata', upload_evidence['valid'] and original == CSV_BYTES
            and self.upload['origin'] == 'upload', upload_evidence)
        again, _ = self.request('/api/files', payload=upload_body, expected_status=201)
        self.check('upload_retry_has_stable_file_identity', again == self.upload and len(self.observe()['files']) == 1, again)
        self.submit('brief', BRIEF, (self.upload['file_id'],))
        brief = self.wait_stage('brief', 6)
        self.input_identity('brief', brief)
        waiting = {affair['affair_id']: affair['version'] for affair in brief['affairs']}
        self.check('two_waiting_affairs_without_output', len(waiting) == 2
            and all(affair['status'] == 'waiting' and affair['goal'] and affair['understanding'] for affair in brief['affairs'])
            and len(brief['files']) == 1 and brief['files'][0]['file_id'] == self.upload['file_id'], brief['affairs'])
        inspection = [entry for entry in brief['inbox'] if entry.get('content', {}).get('subsystem_id') == 'execution.files'
            and entry['content'].get('payload', {}).get('outcome') == 'succeeded'
            and entry['content'].get('payload', {}).get('value', {}).get('row_count') == 5]
        self.check('real_csv_inspection_before_wait', any(entry['content']['payload']['value']['file']['file_id'] == self.upload['file_id']
            and entry['content']['payload']['value']['duplicate_rows'] == 1
            and entry['content']['payload']['value']['empty_rows'] == 1
            and entry['content']['payload']['value']['missing_cells'] == 5 for entry in inspection), inspection)
        clarification = self.replies(brief, self.receipts['brief'][0]['input_id'])
        self.check('clarification_reply_asks_for_date', len(clarification) == 1 and bool(re.search(r'日期|哪天|几号|时间|何时', clarification[0]['text']))
            and not clarification[0]['attachments'], clarification)
        replaced, _ = self.request('/api/reasoner/replace', payload={})
        after_replacement = self.observe()
        self.check('reasoner_replacement_preserves_workspace', replaced.get('replaced') is True
            and {a['affair_id']: a['version'] for a in after_replacement['affairs']} == waiting
            and after_replacement['messages'] == brief['messages'] and after_replacement['files'] == brief['files'], replaced)
        self.milestone('after-replacement', after_replacement)

        self.submit('confirm', CONFIRM)
        final = self.wait_stage('confirm', 8)
        confirmation = self.input_identity('confirm', final)
        self.check('same_two_affairs_resolved_with_new_versions', {a['affair_id'] for a in final['affairs']} == set(waiting)
            and all(a['status'] == 'resolved' and a['version'] > waiting[a['affair_id']] and a['completion_basis'] for a in final['affairs']), final['affairs'])
        linked = {affair_id for link in final['evidence'] if link['entry_id'] == confirmation['entry_id'] for affair_id in link['affair_ids']}
        self.check('confirmation_links_both_affairs', linked == set(waiting), sorted(linked))
        generated = [file for file in final['files'] if file['origin'] == 'generated']
        self.check('exactly_two_new_deliverables', len(final['files']) == 3 and len(generated) == 2
            and {file['name'] for file in generated} == {'参会名单-已清理.csv', '交付说明.md'}, generated)
        csv_file = next(file for file in generated if file['media_type'] == 'text/csv')
        note_file = next(file for file in generated if file['media_type'] == 'text/markdown')
        csv_body, csv_evidence = self.download(csv_file, 'downloaded-cleaned.csv')
        note_body, note_evidence = self.download(note_file, 'downloaded-note.md')
        self.check('download_bytes_match_execution_metadata', csv_evidence['valid'] and note_evidence['valid'], [csv_evidence, note_evidence])
        source_rows = list(csv.reader(io.StringIO(CSV_TEXT)))
        actual_rows = list(csv.reader(io.StringIO(csv_body.decode('utf-8-sig'))))
        expected_rows = [source_rows[index] for index in (0, 1, 2, 5)]
        self.check('clean_csv_has_exact_source_rows_and_preserved_missing_cell', actual_rows == expected_rows, {'actual': actual_rows, 'expected': expected_rows})
        note = note_body.decode('utf-8-sig')
        note_facts = {'event': '星河资料工作会' in note, 'date': bool(re.search(r'2026\s*[-年/.]\s*10\s*[-月/.]\s*20', note)),
            'valid_count': bool(re.search(r'(?:有效|去重后|清理后|最终|人数|参会|记录)[^\n]{0,30}[3三]', note)),
            'duplicate_count': bool(re.search(r'(?:重复|去重)[^\n]{0,30}[1一]', note) or re.search(r'[1一][^\n]{0,15}重复', note)),
            'blank_count': bool(re.search(r'(?:空行|空白|全空)[^\n]{0,30}[1一]', note) or re.search(r'[1一][^\n]{0,15}(?:空行|空白|全空)', note)),
            'missing_person': '许清' in note and '待确认' in note,
            'actual_source_id': self.upload['file_id'] in note, 'policy_source': 'roster-policy-20260912' in note}
        self.check('markdown_contains_actual_delivery_facts', all(note_facts.values()), note_facts)
        source_after, source_evidence = self.download(self.upload, 'downloaded-original-after.csv')
        self.check('original_upload_is_unchanged', source_evidence['valid'] and source_after == CSV_BYTES, source_evidence)

        file_actions = [action for action in final['actions'] if action['draft']['capability'] in ('file.transform_csv', 'file.write', 'artifact.publish', 'file.merge')]
        self.check('one_transform_and_one_write_action', len(file_actions) == 2
            and {action['draft']['capability'] for action in file_actions} == {'file.transform_csv', 'file.write'}, file_actions)
        transform = next(action for action in file_actions if action['draft']['capability'] == 'file.transform_csv')
        transform_reports = self.reports_for(transform, final)
        value = transform_reports[0]['content']['payload'].get('value', {}) if len(transform_reports) == 1 else {}
        self.check('actual_transform_counts_and_sources', value.get('file', {}).get('file_id') == csv_file['file_id']
            and value['file']['parent_file_id'] == self.upload['file_id'] and value['file']['source_file_ids'] == [self.upload['file_id']]
            and (value.get('input_rows'), value.get('output_rows'), value.get('removed_empty_rows'), value.get('removed_duplicate_rows')) == (5, 3, 1, 1), transform_reports)
        self.check_execution_order(file_actions, final, set(waiting))
        final_replies = self.replies(final, self.receipts['confirm'][0]['input_id'])
        self.check('final_reply_attaches_actual_files', len(final_replies) == 1 and bool(final_replies[0]['text'].strip())
            and set(final_replies[0]['attachments']) == {csv_file['file_id'], note_file['file_id']}, final_replies)
        assistants = [message for message in final['messages'] if message['role'] == 'assistant']
        message_evidence = []
        for message in assistants:
            reports = [entry for entry in final['inbox'] if entry.get('content', {}).get('subsystem_id') == 'execution.text'
                and entry['content'].get('payload', {}).get('value', {}).get('message_id') == message['message_id']]
            good = len(reports) == 1 and reports[0]['acked'] and reports[0]['processed']
            if good:
                payload = reports[0]['content']['payload']
                good = (payload['outcome'] == 'succeeded' and payload['value']['text'] == message['text']
                    and payload['value']['attachments'] == message['attachments']
                    and payload['effects']['message_stored'] is True and payload['effects']['client_received'] is False
                    and payload['effects']['human_read'] == 'unknown')
            message_evidence.append({'message_id': message['message_id'], 'valid': good, 'reports': reports})
        self.check('all_assistant_messages_have_reliable_execution_reports', bool(assistants) and all(item['valid'] for item in message_evidence), message_evidence)
        self.check('no_replies_to_silent_archive_or_automatic_results', len(assistants) == 3
            and {message['in_reply_to'] for message in assistants} == {self.receipts[name][0]['input_id'] for name in ('greeting', 'brief', 'confirm')}, assistants)
        entries = [self.matching_inputs(name, final) for name in INPUTS]
        self.check('four_inputs_acked_and_processed', all(len(group) == 1 and group[0]['acked'] and group[0]['processed'] for group in entries)
            and len([message for message in final['messages'] if message['role'] == 'user']) == 4,
            [[{'entry_id': item['entry_id'], 'acked': item['acked'], 'processed': item['processed']} for item in group] for group in entries])
        self.check('eight_independent_memory_flows_succeeded', len(final['flows']) == 8
            and all(flow['status'] == 'succeeded' for flow in final['flows'])
            and all(sum(flow['action'] == action for flow in final['flows']) == 4 for action in ('ingest', 'retrieve')), final['flows'])
        retrievals = [item for entry in final['inbox'] for item in entry.get('content', {}).get('payload', {}).get('value', {}).get('items', [])
            if isinstance(item, dict) and 'roster-policy-20260912' in item.get('text', '')]
        self.check('archive_material_really_resurfaced', any(item.get('material_id') and item.get('source')
            and '编号' in item['text'] for item in retrievals), retrievals)
        self.check('real_llm_and_embedding_calls', self.api_count(final, 'llm') >= 3 and self.api_count(final, 'embedding') >= 4
            and all(any(event.get('transport_status') == 'succeeded' for event in events) for events in final['apis'].values())
            and not any(event.get('transport_status') == 'running' for events in final['apis'].values() for event in events)
            and any(event.get('served_model') for event in final['apis']['llm']), final['apis'])
        self.check('sampling_during_real_api_io', len(self.frames_during_calls) >= 3, sorted(self.frames_during_calls))
        self.check('no_leaked_result_reservations', not final.get('reservations') and self.idle(final), final.get('reservations'))
        if self.voice_enabled:
            self.run_voice(greeting_reply, final)

    def check_execution_order(self, actions, state, affair_ids):
        audit = sorted(self.seen['execution_audit'].values(), key=lambda item: item['sequence'])
        preparation, result_sequences = [], []
        for action in actions:
            request_id = action['request_ref']['request_id']
            prepared = [item for item in audit if item['event'] == 'action_prepared' and action['action_id'] in item['refs']]
            dispatched = [item for item in audit if item['event'] == 'dispatch' and any(request_id in ref for ref in item['refs'])]
            preparing_run = prepared[0]['refs'][-1] if prepared else None
            checks = [item for item in audit if item['event'] == 'checkpoint' and prepared
                      and preparing_run in item['refs'] and item['sequence'] < prepared[0]['sequence']]
            reserve = [request for item in prepared for request in item['requests'] if request['request_ref'] == action['request_ref']]
            expected_versions = dict(action['draft']['expected_versions'])
            actual_versions = {affair['affair_id']: affair['version'] for affair in prepared[0]['affairs']} if prepared else {}
            valid = (len(prepared) == len(dispatched) == len(reserve) == 1 and bool(checks)
                and prepared[0]['sequence'] < dispatched[0]['sequence'] and bool(reserve[0]['reservation'])
                and reserve[0]['reservation']['result_bytes'] >= 65536
                and set(action['draft']['affair_ids']) == set(expected_versions)
                and bool(expected_versions) and all(actual_versions.get(key) == version for key, version in expected_versions.items())
                and any(request['dispatch_count'] == 1 for request in dispatched[0]['requests'] if request['request_ref'] == action['request_ref']))
            reports = self.reports_for(action, state)
            received = [event for event in audit if event['event'] == 'received' and any(entry['entry_id'] in event['refs'] for entry in reports)]
            valid &= len(reports) == 1 and reports[0]['acked'] and reports[0]['processed'] and reports[0]['content']['payload']['outcome'] == 'succeeded'
            if received:
                result_sequences.append(min(event['sequence'] for event in received))
            preparation.append({'action_id': action['action_id'], 'valid': valid, 'prepared': prepared,
                                'dispatch': dispatched, 'received': received,
                                'expected_versions': expected_versions, 'observed_versions_at_prepare': actual_versions})
        self.check('prepare_reservation_and_checkpoint_precede_single_dispatch', all(item['valid'] for item in preparation), preparation)
        resolutions = {affair_id: [event['sequence'] for event in audit if event['event'] in ('checkpoint', 'run_committed')
            and any(affair['affair_id'] == affair_id and affair['status'] == 'resolved' for affair in event['affairs'])] for affair_id in affair_ids}
        self.check('resolution_follows_reliable_file_results', len(result_sequences) == len(actions)
            and all(sequences and min(sequences) > max(result_sequences) for sequences in resolutions.values()),
            {'file_received_sequences': result_sequences, 'resolved_sequences': resolutions})

    def wait_voice(self, operation):
        deadline = time.monotonic() + self.timeout
        while operation['status'] not in ('succeeded', 'failed', 'cancelled'):
            self.observe()
            if time.monotonic() >= deadline:
                raise AcceptanceError('Voice operation timed out: ' + operation['operation_id'])
            time.sleep(.5)
            operation, _ = self.request('/api/voice/operations/' + operation['operation_id'])
            self.voice_operations[operation['operation_id']] = operation
        return operation

    def run_voice(self, greeting, before_voice):
        self.stage = 'real-voice-roundtrip'
        self.check('voice_dependencies_ready', before_voice['voice']['tts']['ready'] and before_voice['voice']['asr']['ready'], before_voice['voice'])
        body = {'request_id': 'chat-acceptance-tts', 'message_id': greeting['message_id']}
        accepted, _ = self.request('/api/voice/synthesize', payload=body, expected_status=202)
        synthesized = self.wait_voice(accepted)
        result = synthesized.get('result') or {}
        audio = b''
        if synthesized['status'] == 'succeeded':
            audio, audio_meta = self.request(result['audio_url'], expected_mime=result['media_type'])
            (self.output / 'actual-reply.mp3').write_bytes(audio)
        tts_state = self.observe()
        tts_requests = [request for request in tts_state.get('requests', [])
                        if request['request_ref']['request_id'] == body['request_id']]
        self.check('real_tts_operation_and_audio', synthesized['status'] == 'succeeded' and len(audio) == result.get('bytes_written')
            and len(audio) > 128 and hashlib.sha256(audio).hexdigest() == result.get('sha256')
            and result.get('backend') == 'edge-tts' and result.get('message_id') == greeting['message_id']
            and len(tts_requests) == 1 and tts_requests[0]['arguments']['text'] == greeting['text']
            and synthesized['effects']['audio_produced'] is True, {'operation': synthesized, 'requests': tts_requests})
        again, _ = self.request('/api/voice/synthesize', payload=body, expected_status=202)
        self.check('tts_retry_preserves_operation', again['operation_id'] == synthesized['operation_id']
            and again['result'] == synthesized['result'], again)
        voice_python = Path(__file__).resolve().parents[1] / '.venv-voice' / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
        conversion = '''import json,sys,numpy as np,soundfile as sf
audio,rate=sf.read(sys.argv[1],dtype="float32",always_2d=True)
mono=audio.mean(axis=1)
count=round(len(mono)*16000/rate)
assert 1600<=count<=720000,"TTS roundtrip requires 0.1..45 seconds"
converted=np.interp(np.arange(count)*rate/16000,np.arange(len(mono)),mono)
sf.write(sys.argv[2],converted,16000,subtype="PCM_16",format="WAV")
print(json.dumps({"source_rate":rate,"frames":count,"sample_rate":16000,"channels":1,"duration_seconds":count/16000}))
'''
        converted = subprocess.run([str(voice_python), '-I', '-c', conversion, str(self.output / 'actual-reply.mp3'),
            str(self.output / 'actual-reply-16khz.wav')], capture_output=True, text=True, timeout=45, check=False)
        self.save('audio-conversion.json', {'exit_code': converted.returncode, 'stdout': converted.stdout, 'stderr': converted.stderr})
        self.check('tts_audio_converted_to_real_pcm_wav', converted.returncode == 0 and (self.output / 'actual-reply-16khz.wav').is_file(),
            {'exit_code': converted.returncode, 'stdout': converted.stdout, 'stderr': converted.stderr})
        wav = (self.output / 'actual-reply-16khz.wav').read_bytes()
        recognized, _ = self.request('/api/voice/transcribe', payload={'request_id': 'chat-acceptance-asr',
            'audio_base64': base64.b64encode(wav).decode('ascii'), 'mime_type': 'audio/wav'}, expected_status=202)
        recognized = self.wait_voice(recognized)
        transcript = (recognized.get('result') or {}).get('text', '')
        normalize = lambda text: ''.join(char.lower() for char in text if char.isalnum())
        similarity = SequenceMatcher(None, normalize(greeting['text']), normalize(transcript)).ratio()
        self.check('real_asr_roundtrip', recognized['status'] == 'succeeded' and bool(transcript.strip())
            and 'sherpa' in recognized['result']['backend'].lower() and similarity >= .6
            and recognized['effects']['transcription_produced'] is True,
            {'operation': recognized, 'reference': greeting['text'], 'similarity': similarity,
             'source': 'actual TTS audio converted to PCM WAV; not a human microphone recording'})
        deadline = time.monotonic() + self.timeout
        while True:
            final = self.observe()
            voice_reports = [entry for entry in final['inbox'] if entry.get('content', {}).get('subsystem_id') == 'execution.voice']
            if len(voice_reports) == 2 and all(entry['acked'] and entry['processed'] for entry in voice_reports) and self.idle(final):
                break
            if time.monotonic() >= deadline:
                raise AcceptanceError('Voice reports did not reach reliable idle barrier')
            time.sleep(.5)
        self.check('voice_results_reliably_received', {entry['content']['operation_id'] for entry in voice_reports}
            == {synthesized['operation_id'], recognized['operation_id']}
            and all(entry['content']['payload']['outcome'] == 'succeeded' for entry in voice_reports), voice_reports)
        self.check('voice_does_not_send_unconfirmed_transcript', final['messages'] == before_voice['messages']
            and final['files'] == before_voice['files'], {'message_count': len(final['messages']), 'file_count': len(final['files'])})
        self.milestone('voice-completed', final)

    def run(self):
        error, completed = None, False
        try:
            self.output.mkdir(parents=True, exist_ok=True)
            if any(self.output.iterdir()):
                raise AcceptanceError('Output directory must be empty; existing evidence remains untouched')
            self.output_owned = True
            self.run_steps()
            completed = True
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
            print('CHAT ACCEPTANCE FAILED:', error, flush=True)
        except BaseException as exc:
            error = f'{type(exc).__name__}: interrupted; actual server operations may still be running'
            raise
        finally:
            if self.output_owned:
                try:
                    self.observe()
                except Exception as exc:
                    error = error or f'Final observation failed: {type(exc).__name__}: {exc}'
                if self.state is not None:
                    self.save('last-state.json', self.state)
                self.save('observed-trace.json', [self.trace[key] for key in sorted(self.trace)])
                self.save('observed-public-records.json', {key: list(values.values()) for key, values in self.seen.items()})
                self.save('http-requests.json', self.http_requests)
                self.save('voice-operations.json', self.voice_operations)
                done = {item['name']: {**item, 'status': 'passed' if item['passed'] else 'failed'} for item in self.checks}
                checks = [done.get(name, {'name': name, 'passed': False, 'status': 'not_run', 'evidence': 'Execution stopped before this check'}) for name in self.required]
                if not self.voice_enabled:
                    checks += [{'name': name, 'passed': False, 'status': 'not_run', 'optional': True, 'evidence': '--voice not requested'} for name in VOICE_CHECKS]
                self.result = {'passed': completed and error is None and all(name in done and done[name]['passed'] for name in self.required),
                    'completed': completed, 'error': error, 'stage': self.stage, 'base_url': self.url,
                    'verification_kind': 'real_chat_http_client', 'voice_requested': self.voice_enabled,
                    'required_check_count': len(self.required), 'checks': checks, 'milestones': self.milestones,
                    'started_at': datetime.fromtimestamp(self.started, timezone.utc).isoformat(),
                    'elapsed_s': round(time.monotonic() - self.started_monotonic, 2),
                    'browser_visual_verified': False, 'browser_clicks_verified': False, 'human_microphone_verified': False,
                    'speaker_playback_verified': False, 'limits': 'Real HTTP/model/embedding/file effects; optional real TTS to local ASR roundtrip. '
                        'No simulated decisions or injected success states. Browser visual interaction, human microphone and speaker playback remain unverified. Runtime stays running.'}
                self.save('results.json', self.result)
        return getattr(self, 'result', {'passed': False, 'error': error, 'checks': []})


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', type=local_origin, default='http://127.0.0.1:8770')
    parser.add_argument('--output', default='artifacts/chat-validation/attempt-01')
    parser.add_argument('--timeout', type=int, default=360, help='Seconds allowed at each actual state barrier')
    parser.add_argument('--voice', action='store_true', help='Also run actual assistant TTS and local ASR on its generated audio')
    args = parser.parse_args(argv)
    if not 30 <= args.timeout <= 900:
        parser.error('--timeout must be within 30..900 seconds')
    result = ChatAcceptance(args.url, args.output, args.timeout, voice=args.voice).run()
    print('PASS' if result['passed'] else 'FAIL', sum(check.get('status') == 'passed' for check in result['checks']),
          '/', result.get('required_check_count', 0), 'required checks;', result.get('elapsed_s', 0), 'seconds', flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
