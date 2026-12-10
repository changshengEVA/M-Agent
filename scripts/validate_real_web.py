"""Opt-in real localhost HTTP acceptance; this is not a browser/UI test.

The server must already be running with an unused real runtime. This client
submits only scenario user inputs and one idle reasoner replacement, then
checks public observations and downloads the actual published artifact.
It never resets state, replaces model decisions, or fabricates execution facts.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from m_agent.real_scenario import content_requirements


class AcceptanceError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AcceptanceError('HTTP redirects are forbidden for this localhost acceptance client')


class AssetReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = set()
        self.ids = set()
        self.links = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get('id'):
            self.ids.add(attributes['id'])
        if tag == 'a' and attributes.get('href'):
            self.links.add(attributes['href'])
        if tag == 'script' and attributes.get('src'):
            self.references.add(attributes['src'])
        if tag == 'link' and attributes.get('href'):
            self.references.add(attributes['href'])


def local_origin(value):
    try:
        url = urlsplit(value)
        port = url.port or 80
    except ValueError:
        raise argparse.ArgumentTypeError('Use an http://127.0.0.1:PORT or http://localhost:PORT URL') from None
    if (url.scheme != 'http' or url.hostname not in ('127.0.0.1', 'localhost')
            or url.username is not None or url.password is not None
            or url.path not in ('', '/') or url.query or url.fragment or not 1 <= port <= 65535):
        raise argparse.ArgumentTypeError('Only a plain localhost HTTP origin is allowed')
    return f'http://{url.hostname}:{port}'


class Acceptance:
    max_response_bytes = 8 * 1024 * 1024

    def __init__(self, url, output, timeout=300):
        self.url = url
        self.output = Path(output)
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())
        self.checks = []
        self.milestones = []
        self.receipts = {}
        self.state = None
        self.trace = {}
        self.execution_audit = {}
        self.frames_during_calls = set()
        self.started = time.time()
        self.started_monotonic = time.monotonic()
        self.last_progress = 0.0
        self.stage = 'startup'
        self.output_owned = False

    def save(self, name, value):
        path = self.output / name
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        return str(path)

    def check(self, name, passed, evidence):
        item = {'name': name, 'passed': bool(passed), 'evidence': evidence}
        self.checks.append(item)
        if not passed:
            raise AcceptanceError(name)

    def request(self, route, *, payload=None, expected_status=200, expected_mime='application/json'):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        headers = {'Accept': expected_mime}
        if data is not None:
            headers.update({'Origin': self.url, 'Content-Type': 'application/json'})
        request = Request(self.url + route, data=data, headers=headers, method='GET' if data is None else 'POST')
        try:
            with self.opener.open(request, timeout=15) as response:
                status = response.status
                mime = response.headers.get_content_type()
                length = response.headers.get('Content-Length')
                disposition = response.headers.get('Content-Disposition')
                body = response.read(self.max_response_bytes + 1)
        except HTTPError as error:
            raise AcceptanceError(f'{request.method} {route} returned HTTP {error.code}; no automatic mutation retry') from None
        except (URLError, TimeoutError, OSError):
            raise AcceptanceError(f'{request.method} {route} failed or timed out; inspect server state before retrying') from None
        if status != expected_status or mime != expected_mime:
            raise AcceptanceError(f'{route} returned status {status}, MIME {mime}; expected {expected_status}, {expected_mime}')
        if not body or len(body) > self.max_response_bytes:
            raise AcceptanceError(f'{route} returned an empty or oversized body')
        if length is None or not length.isdecimal() or int(length) != len(body):
            raise AcceptanceError(f'{route} Content-Length does not match actual bytes')
        meta = {'route': route, 'status': status, 'mime': mime, 'bytes': len(body),
                'sha256': hashlib.sha256(body).hexdigest(), 'content_disposition': disposition}
        if expected_mime == 'application/json':
            try:
                value = json.loads(body.decode('utf-8'))
            except (ValueError, UnicodeError):
                raise AcceptanceError(f'{route} returned invalid UTF-8 JSON') from None
            if not isinstance(value, dict):
                raise AcceptanceError(f'{route} returned a non-object JSON body')
            return value, meta
        return body, meta

    @staticmethod
    def api_count(state, kind):
        return max((event['call'] for event in state['apis'][kind]), default=0)

    def observe(self):
        state, _ = self.request('/api/state')
        self.state = state
        for event in state.get('trace', []):
            self.trace[event['sequence']] = event
        for event in state.get('execution_audit', []):
            self.execution_audit[event['sequence']] = event
        # Retain observations, not fake clock advances. Every sampled frame ID
        # here came from the running production center during actual API I/O.
        if any(event.get('transport_status') == 'running' or event.get('status') == 'running'
               for events in state.get('apis', {}).values() for event in events):
            self.frames_during_calls.add(state['status']['frames'])
        if state.get('mode') != 'real' or state['status'].get('phase') != 'running':
            raise AcceptanceError('Server is not a running real runtime')
        if state['status'].get('fault'):
            raise AcceptanceError('Control center reported a fault')
        failed_flows = [flow['flow_id'] for flow in state['flows']
                        if flow['status'] in ('failed', 'rejected', 'needs_intervention', 'cancelled')]
        if failed_flows:
            raise AcceptanceError('Automatic information processing has terminal failed flows: ' + ','.join(failed_flows))
        now = time.monotonic()
        if now - self.last_progress >= 15:
            self.last_progress = now
            self.save('running-state.json', state)
            print('progress', json.dumps({'stage': self.stage, 'elapsed_s': round(now - self.started_monotonic, 1),
                'status': state['status'], 'llm_calls': self.api_count(state, 'llm'),
                'embedding_calls': self.api_count(state, 'embedding')}, ensure_ascii=False), flush=True)
        return state

    @staticmethod
    def idle(state):
        pending_actions = []
        for action in state['actions']:
            if action.get('status') == 'abandoned':
                continue
            ref = action['request_ref']
            terminal_received = any(entry.get('content', {}).get('kind') in ('request.finished', 'operation.finished')
                and all(entry['content'].get(key) == ref[key] for key in ('subsystem_id', 'instance_id', 'request_id'))
                for entry in state['inbox'])
            if not terminal_received:
                pending_actions.append(action['action_id'])
        snapshots = [source.get('snapshot') for source in (state.get('pss') or {}).get('sources', [])]
        return (state['status']['run_id'] is None and state['status']['pending_flows'] == 0
                and not pending_actions
                and not any(record['status'] == 'active' for record in state.get('continuations', []))
                and not any(snapshot and snapshot.get('active_requests') for snapshot in snapshots)
                and not any(not entry.get('processed') and entry.get('eligible') and entry.get('assigned_run') is None
                            for entry in state['inbox'])
                and not any(event.get('transport_status') == 'running'
                            for events in state['apis'].values() for event in events))

    def matching_inputs(self, name, state):
        receipt, text = self.receipts[name]
        return [entry for entry in state['inbox'] if entry.get('content', {}).get('kind') == 'input.received'
                and entry['content']['request_id'] == receipt['request_ref']['request_id']]

    def wait_stage(self, name, expected_flows):
        self.stage = name
        deadline = time.monotonic() + self.timeout
        while True:
            state = self.observe()
            entries = self.matching_inputs(name, state)
            if entries and len(state['flows']) >= expected_flows and self.idle(state):
                return self.milestone(name, state)
            if time.monotonic() >= deadline:
                raise AcceptanceError(f'Timed out after {self.timeout}s waiting for {name} public-state barrier')
            # Polling tests a state predicate; it does not control or delay the
            # runtime's actions, API calls, memory, PSS sampling, or decisions.
            time.sleep(.5)

    def milestone(self, name, state):
        path = self.save(name + '.json', state)
        self.milestones.append({'name': name, 'elapsed_s': round(time.monotonic() - self.started_monotonic, 2), 'evidence': path})
        print('milestone', name, 'runs', state['status']['runs'], 'affairs', len(state['affairs']), 'files', len(state['files']), flush=True)
        return state

    def submit(self, name, text):
        reply, meta = self.request('/api/input', payload={'text': text}, expected_status=202)
        receipt = reply.get('subsystem_reply', {}).get('receipt')
        self.check(name + '_accepted_over_http', isinstance(receipt, dict) and bool(receipt.get('input_id'))
                   and bool(receipt.get('request_ref')) and bool(receipt.get('report_id')), {'http': meta, 'reply': reply})
        self.receipts[name] = receipt, text

    def reliable_input(self, name, state):
        receipt, text = self.receipts[name]
        entries = self.matching_inputs(name, state)
        valid = len(entries) == 1
        if valid:
            report = entries[0]['content']
            ref = receipt['request_ref']
            valid = (report['report_id'] == receipt['report_id'] and report['subsystem_id'] == ref['subsystem_id']
                     and report['instance_id'] == ref['instance_id'] and report['request_id'] == ref['request_id']
                     and report['payload']['input']['input_id'] == receipt['input_id']
                     and report['payload']['input']['text'] == text)
        self.check(name + '_unique_reliable_identity', valid,
                   {'receipt': receipt, 'entry_ids': [entry['entry_id'] for entry in entries]})
        return entries[0]

    @staticmethod
    def publication_actions(state):
        return [action for action in state['actions'] if action['draft']['capability'] in
                ('artifact.publish', 'file.write', 'file.merge', 'file.transform_csv')]

    @staticmethod
    def only_conversation_or_read_actions(state):
        # The original page had no message channel. Acknowledging a brief now
        # has its own actual action, while file publication must still wait.
        return all(action['draft']['capability'] in ('message.send', 'file.list', 'file.read', 'file.inspect_csv', 'artifact.read')
                   for action in state['actions'])

    def run(self):
        error = None
        result = None
        completed = False
        try:
            self.output.mkdir(parents=True, exist_ok=True)
            if any(self.output.iterdir()):
                raise AcceptanceError('Output directory must be empty; existing evidence will not be overwritten')
            self.output_owned = True
            resources = {}
            for path, mime in (('/', 'text/html'), ('/static/app.js', 'text/javascript'), ('/static/style.css', 'text/css'),
                               ('/monitor', 'text/html'), ('/static/monitor.js', 'text/javascript'), ('/static/monitor.css', 'text/css')):
                body, meta = self.request(path, expected_mime=mime)
                resources[path] = meta
                self.check('static_' + meta['route'], bool(body), meta)
                if path == '/':
                    parser = AssetReferences()
                    parser.feed(body.decode('utf-8'))
                    self.check('html_references_actual_assets', {'/static/app.js', '/static/style.css'} <= parser.references, sorted(parser.references))
                    self.check('chat_has_actual_message_file_voice_controls_and_monitor_link',
                               {'messages', 'input-form', 'input-text', 'upload-button', 'record-button', 'reply-audio'} <= parser.ids
                               and '/monitor' in parser.links and 'affairs' not in parser.ids,
                               {'ids': sorted(parser.ids), 'links': sorted(parser.links)})
                elif path == '/monitor':
                    parser = AssetReferences()
                    parser.feed(body.decode('utf-8'))
                    self.check('independent_monitor_has_actual_assets_and_architecture_ledgers',
                               {'/static/monitor.js', '/static/monitor.css'} <= parser.references
                               and {'frame-count', 'received-count', 'acked-count', 'processed-count', 'ingest-count',
                                    'retrieve-count', 'affairs', 'actions', 'execution-audit', 'voice-operations'} <= parser.ids,
                               {'ids': sorted(parser.ids), 'assets': sorted(parser.references)})
            self.save('http-assets.json', resources)
            self.stage = 'fresh-state'
            initial = self.observe()
            fresh = (not initial['inbox'] and not initial['affairs'] and not initial['activities']
                     and not initial['actions'] and not initial['files'] and not initial['flows'] and not initial['runs']
                     and not initial.get('messages')
                     and self.api_count(initial, 'llm') == 0 and self.api_count(initial, 'embedding') == 0)
            self.check('fresh_real_runtime_required', fresh,
                       {'status': initial['status'], 'llm_calls': self.api_count(initial, 'llm'), 'embedding_calls': self.api_count(initial, 'embedding')})
            self.milestone('00-fresh-state', initial)
            scenario, _ = self.request('/api/scenario')
            self.check('scenario_loaded_from_server', set(scenario) == {'archive', 'brief', 'confirm'}
                       and all(isinstance(text, str) and text.strip() for text in scenario.values()), list(scenario))
            self.save('scenario-inputs.json', scenario)

            self.submit('archive', scenario['archive'])
            archive = self.wait_stage('archive', 2)
            archive_entry = self.reliable_input('archive', archive)
            self.check('archive_internal_activity_without_affair_or_file_output', not archive['affairs'] and not archive['files']
                       and self.only_conversation_or_read_actions(archive) and archive_entry['acked'] and archive_entry['processed']
                       and any(archive_entry['entry_id'] in activity['evidence_ids'] and not activity['affair_ids'] for activity in archive['activities']),
                       {'entry_id': archive_entry['entry_id'], 'activities': archive['activities'], 'affairs': archive['affairs'], 'files': archive['files']})

            self.submit('brief', scenario['brief'])
            brief = self.wait_stage('brief', 4)
            self.reliable_input('brief', brief)
            original = {affair['affair_id']: affair['version'] for affair in brief['affairs']}
            self.check('two_waiting_affairs_without_file_output', len(original) == 2 and not brief['files']
                       and self.only_conversation_or_read_actions(brief)
                       and all(affair['status'] == 'waiting' and affair['goal'] and affair['understanding'] for affair in brief['affairs']), brief['affairs'])
            reply, meta = self.request('/api/reasoner/replace', payload={})
            self.check('idle_reasoner_replacement_via_http', reply.get('replaced') is True and reply['status']['run_id'] is None, {'http': meta, 'reply': reply})
            after_replace = self.observe()
            self.check('workspace_survives_reasoner_replacement', {affair['affair_id']: affair['version'] for affair in after_replace['affairs']} == original,
                       after_replace['affairs'])
            self.milestone('after-reasoner-replacement', after_replace)

            self.submit('confirm', scenario['confirm'])
            final = self.wait_stage('confirm', 6)
            confirm_entry = self.reliable_input('confirm', final)
            self.check('same_two_affairs_resolved_with_new_versions', {affair['affair_id'] for affair in final['affairs']} == set(original)
                       and all(affair['version'] > original[affair['affair_id']] and affair['status'] == 'resolved' and affair['completion_basis']
                               for affair in final['affairs']), final['affairs'])
            linked = {affair_id for link in final['evidence'] if link['entry_id'] == confirm_entry['entry_id'] for affair_id in link['affair_ids']}
            self.check('one_confirmation_links_two_affairs', linked == set(original), sorted(linked))
            self.check('one_actual_file', len(final['files']) == 1, final['files'])
            artifact = final['files'][0]
            artifact_id = artifact.get('artifact_id') or artifact['file_id']
            route = ('/api/artifacts/' if artifact.get('artifact_id') else '/api/files/') + quote(artifact_id, safe='')
            body, download_meta = self.request(route, expected_mime='text/markdown')
            (self.output / 'downloaded-artifact.md').write_bytes(body)
            self.check('download_matches_publication_evidence', len(body) == artifact.get('bytes_written', artifact.get('size_bytes'))
                       and hashlib.sha256(body).hexdigest() == artifact['sha256']
                       and bool(download_meta['content_disposition'] and download_meta['content_disposition'].startswith('attachment;')),
                       {'http': download_meta, 'artifact': artifact})
            facts, sponsor_lines = content_requirements(body.decode('utf-8'))
            self.check('downloaded_real_model_content_requirements', all(facts.values()),
                       {'facts': facts, 'missing': [name for name, passed in facts.items() if not passed], 'sponsor_lines_for_review': sponsor_lines})
            actions = self.publication_actions(final)
            self.check('one_stable_file_publication_action', len(actions) == 1 and
                       actions[0]['draft']['capability'] in ('artifact.publish', 'file.write'), actions)
            action = actions[0]
            reports = [entry for entry in final['inbox'] if entry.get('content', {}).get('subsystem_id') == action['request_ref']['subsystem_id']
                       and entry['content'].get('request_id') == action['request_ref']['request_id']]
            value = reports[0]['content']['payload'].get('value') if len(reports) == 1 else None
            published = value.get('file') if isinstance(value, dict) and 'file' in value else value
            self.check('reliable_execution_report_matches_actual_download', len(reports) == 1 and reports[0]['acked'] and reports[0]['processed']
                       and reports[0]['content']['instance_id'] == action['request_ref']['instance_id']
                       and reports[0]['content'].get('operation_id') is not None
                       and reports[0]['content']['payload']['outcome'] == 'succeeded'
                       and isinstance(published, dict) and bool(published)
                       and all(artifact.get(key) == item for key, item in published.items())
                       and (published.get('artifact_id') or published.get('file_id')) == artifact_id
                       and reports[0]['content']['payload']['effects']['published'] is True
                       and reports[0]['content']['payload']['effects']['output_stopped_confirmed'] is True
                       and action['draft']['arguments']['content'].encode('utf-8') == body,
                       {'action_id': action['action_id'], 'reports': reports})
            request_id = action['request_ref']['request_id']
            dispatched = [event for event in self.trace.values() if event['event'] == 'dispatch'
                          and any(request_id in reference for reference in event['refs'])]
            prepared = [event for event in self.trace.values() if event['event'] == 'action_prepared' and action['action_id'] in event['refs']]
            self.check('observed_prepare_precedes_single_dispatch', len(prepared) == 1 and len(dispatched) == 1
                       and prepared[0]['sequence'] < dispatched[0]['sequence'], {'prepared': prepared, 'dispatches': dispatched})
            boundary = [event for event in self.execution_audit.values() if event['event'] == 'dispatch'
                        and any(intent['request_ref'] == action['request_ref'] for intent in event['requests'])]
            reservation = next((intent.get('reservation') for event in boundary for intent in event['requests']
                                if intent['request_ref'] == action['request_ref']), None)
            self.check('file_result_capacity_reserved_at_actual_dispatch', len(boundary) == 1
                       and isinstance(reservation, dict) and reservation['request_ref'] == action['request_ref']
                       and reservation['result_bytes'] >= len(json.dumps(reports[0]['content'], ensure_ascii=False).encode('utf-8')),
                       {'boundary': boundary, 'reservation': reservation})
            delivery_messages = [message for message in final.get('messages', []) if message['role'] == 'assistant'
                                 and message.get('in_reply_to') == self.receipts['confirm'][0]['input_id']
                                 and artifact_id in message.get('attachments', [])]
            self.check('actual_chat_delivery_attaches_verified_file', len(delivery_messages) == 1
                       and bool(delivery_messages[0]['text']), delivery_messages)
            inputs = [self.reliable_input(name, final) for name in ('archive', 'brief', 'confirm')]
            self.check('three_inputs_acked_and_processed', len({entry['entry_id'] for entry in inputs}) == 3
                       and all(entry['acked'] and entry['processed'] for entry in inputs),
                       [{'entry_id': entry['entry_id'], 'acked': entry['acked'], 'processed': entry['processed']} for entry in inputs])
            self.check('six_separate_automatic_flows_succeeded', len(final['flows']) == 6 and all(flow['status'] == 'succeeded' for flow in final['flows'])
                       and sum(flow['action'] == 'ingest' for flow in final['flows']) == 3
                       and sum(flow['action'] == 'retrieve' for flow in final['flows']) == 3, final['flows'])
            self.check('real_llm_and_embedding_calls_observed', self.api_count(final, 'llm') > 1 and self.api_count(final, 'embedding') >= 3
                       and all(event.get('transport_status') == 'succeeded' for events in final['apis'].values() for event in events),
                       {'llm_calls': self.api_count(final, 'llm'), 'embedding_calls': self.api_count(final, 'embedding'), 'apis': final['apis']})
            self.check('sampling_advances_during_actual_api_io', len(self.frames_during_calls) >= 3, sorted(self.frames_during_calls))
            completed = True
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
            print('HTTP ACCEPTANCE FAILED:', error, flush=True)
        except BaseException as exc:
            error = f'{type(exc).__name__}: interrupted; actual server operations may still be running'
            print('HTTP ACCEPTANCE INTERRUPTED:', error, flush=True)
            raise
        finally:
            # Never stop or reset the user's server. Preserve actual public
            # evidence; an HTTP timeout does not mean the user input rolled back.
            if self.output_owned:
                try:
                    state, _ = self.request('/api/state')
                    self.state = state
                except Exception as snapshot_error:
                    error = error or f'Final public snapshot failed ({type(snapshot_error).__name__})'
                if self.state is not None:
                    self.save('last-state.json', self.state)
                self.save('observed-trace.json', [self.trace[key] for key in sorted(self.trace)])
                self.save('execution-audit.json', [self.execution_audit[key] for key in sorted(self.execution_audit)])
                result = {'passed': completed and error is None and all(check['passed'] for check in self.checks), 'error': error,
                    'completed': completed,
                    'verification_kind': 'real_http_client', 'base_url': self.url,
                    'started_at': datetime.fromtimestamp(self.started, timezone.utc).isoformat(),
                    'elapsed_s': round(time.monotonic() - self.started_monotonic, 2), 'checks': self.checks,
                    'milestones': self.milestones, 'ui_visual_verified': False, 'browser_clicks_verified': False,
                    'limits': 'Actual localhost HTTP requests, real model/embedding calls and real artifact download. Browser rendering, JavaScript execution and visual/click interaction were NOT verified. The runtime remains running.'}
                self.save('results.json', result)
        return result or {'passed': False, 'error': error, 'checks': self.checks}


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', type=local_origin, default='http://127.0.0.1:8765')
    parser.add_argument('--output', default='artifacts/real-validation/web')
    parser.add_argument('--timeout', type=int, default=300, help='Maximum seconds for each public-state barrier')
    args = parser.parse_args(argv)
    if not 1 <= args.timeout <= 900:
        parser.error('--timeout must be within 1..900 seconds')
    result = Acceptance(args.url, args.output, args.timeout).run()
    print('PASS' if result['passed'] else 'FAIL', len(result['checks']), 'HTTP checks', result.get('elapsed_s', 0), 'seconds', flush=True)
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
