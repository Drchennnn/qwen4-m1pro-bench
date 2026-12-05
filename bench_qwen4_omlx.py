"""Serial oMLX benchmark. See README.md for environment, timings and reproduction."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import uuid


def output(*cmd):
    return subprocess.run(cmd, text=True, capture_output=True, check=False).stdout.strip()


def memory():
    stats = {}
    pids = output('pgrep', '-x', 'omlx-server').split()
    if len(pids) == 1:
        pid = int(pids[0])
        rss = output('ps', '-p', str(pid), '-o', 'rss=')
        if rss:
            stats['rss_mib'] = round(int(rss) / 1024, 2)
        buf = ctypes.create_string_buffer(256)
        if ctypes.CDLL('/usr/lib/libproc.dylib').proc_pid_rusage(pid, 2, ctypes.byref(buf)) == 0:
            stats['footprint_mib'] = round(struct.unpack_from('=Q', buf, 72)[0] / 2**20, 2)
    pct = re.search(r'(\d+)%', output('memory_pressure', '-Q'))
    swap = re.search(r'used\s*=\s*([\d.]+)([KMG])', output('sysctl', '-n', 'vm.swapusage'))
    if pct:
        stats['free_pct'] = int(pct[1])
    if swap:
        stats['swap_mib'] = round(float(swap[1]) * {'K':1/1024, 'M':1, 'G':1024}[swap[2]], 2)
    return stats


class Bench:
    def __init__(self, args):
        self.base = args.base_url.rstrip('/').removesuffix('/v1')
        self.auth = args.credential or os.environ.get('OMLX_BENCH_TOKEN')
        if not self.auth and urlsplit(self.base).hostname in ('127.0.0.1','localhost','::1'):
            settings = Path.home() / '.omlx' / 'settings.json'
            if settings.is_file():
                try:
                    self.auth = (json.loads(settings.read_text()).get('auth') or {}).get('api' + '_key')
                except (OSError, ValueError):
                    self.auth = None
        self.model = args.model
        self.run_id = args.run_id or uuid.uuid4().hex[:12]
        self.out = Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.file = self.out / 'requests.json'
        if self.file.exists():
            raise SystemExit('Output already contains requests.json. Choose a new directory.')
        self.rows = []

    def save(self):
        tmp = self.file.with_suffix('.tmp')
        tmp.write_text(json.dumps({'run_id':self.run_id, 'model':self.model, 'requests':self.rows}, ensure_ascii=False, indent=2))
        tmp.replace(self.file)

    def note(self, row, data):
        row.setdefault('evaluation', {}).update(data)
        self.save()

    def chat(self, label, messages, effort='off', max_tokens=256, **kwargs):
        payload = dict(model=self.model, messages=messages, stream=True, temperature=0,
                       chat_template_kwargs={'reasoning_effort':effort}, max_tokens=max_tokens,
                       stream_options={'include_usage':True})
        payload.update(kwargs)
        return self.request(label, payload, False)

    def messages(self, label, payload):
        return self.request(label, dict(payload, model=self.model, stream=True), True)

    def request(self, label, payload, anthropic):
        headers = {'Content-Type':'application/json'}
        if anthropic:
            headers['anthropic-version'] = '2023-06-01'
            if self.auth: headers['x-api-key'] = self.auth
        elif self.auth:
            headers['Authorization'] = 'Bearer ' + self.auth
        path = '/v1/messages' if anthropic else '/v1/chat/completions'
        body = json.dumps(payload, ensure_ascii=False).encode()
        row = dict(label=label, endpoint=path, parameters={k:v for k,v in payload.items() if k not in ('messages','tools','system')},
                   body_sha256=hashlib.sha256(body).hexdigest(), answer='', finish=None, usage={},
                   status=None, ttft_client_s=None, answer_s=None, before=memory(), pressure_samples=[])
        if anthropic: row['events'] = []
        stop = threading.Event()
        def monitor():
            while not stop.wait(3):
                row['pressure_samples'].append(dict(t=round(time.monotonic()-t0,2), **memory()))
        print('START', label, row['before'], flush=True)
        t0 = time.monotonic()
        th = threading.Thread(target=monitor,daemon=True)
        th.start()
        try:
            with urlopen(Request(self.base + path, body, headers), timeout=720) as response:
                row['status'] = response.status
                for line in response:
                    if not line.startswith(b'data:'): continue
                    chunk = line[5:].strip()
                    if chunk == b'[DONE]': break
                    obj = json.loads(chunk)
                    if 'error' in obj:
                        row['error'] = 'SSE error: ' + str((obj.get('error') or {}).get('type', 'unknown'))
                        break
                    now = round(time.monotonic()-t0,3)
                    if anthropic:
                        row['events'].append(obj)
                        msg = obj.get('message',{})
                        row['usage'].update(msg.get('usage',{}))
                        row['usage'].update(obj.get('usage',{}))
                        delta = obj.get('delta',{})
                        ans = delta.get('text','')
                        tool = obj.get('content_block',{}).get('type')=='tool_use' or bool(delta.get('partial_json'))
                        reason = delta.get('thinking','')
                        if delta.get('stop_reason'): row['finish'] = delta['stop_reason']
                    else:
                        if obj.get('usage'): row['usage'] = obj['usage']
                        choice = (obj.get('choices') or [{}])[0]
                        delta = choice.get('delta') or {}
                        ans = delta.get('content') or ''
                        reason = delta.get('reasoning_content') or ''
                        tool = bool(delta.get('tool_calls'))
                        if choice.get('finish_reason'): row['finish']=choice['finish_reason']
                    if (ans.strip() or reason or tool) and row['ttft_client_s'] is None: row['ttft_client_s']=now
                    if (ans.strip() or tool) and row['answer_s'] is None: row['answer_s']=now
                    row['answer'] += ans
        except HTTPError as exc:
            row.update(status=exc.code, error=f'HTTP {exc.code}')
            # Save only non-sensitive error categories, never raw server error paths.
            message = exc.read().decode(errors='replace').lower()
            row['error_category'] = next((w for w in ('memory','context','image','authentication','validation') if w in message),'unspecified')
        except (OSError,ValueError) as exc:
            row['error'] = type(exc).__name__
        finally:
            row['wall_s'] = round(time.monotonic()-t0,3)
            stop.set()
            th.join()
            row['after'] = memory()
            self.rows.append(row)
            self.save()
        print('END', label, row['status'], row['finish'], row['wall_s'], row['usage'], flush=True)
        return row


def probe(api, label):
    return api.chat(label,[{'role':'user','content':'以中文详细解释 Python 生成器与列表遍历的执行差异，并给出示例。'}],max_tokens=192)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base-url', default='http://127.0.0.1:8000')
    p.add_argument('--api-key',dest='credential')
    p.add_argument('--model',default='Qwen4-35B-A3B-oQ3e-mtp')
    p.add_argument('--out',default='benchmark-run')
    p.add_argument('--run-id')
    p.add_argument('--vocab', help='Local tiktoken.model for this Qwen4 tokenizer')
    p.add_argument('--log-file', help='Path to oMLX server.log for MTP activation parsing')
    p.add_argument('--ab-rounds', type=int, default=1, help='MTP A/B pairs (2+ uses order-balanced ABBA)')
    p.add_argument('--sections',default='long,sampling,ab,vision,anthropic')
    args=p.parse_args()
    if args.vocab:
        os.environ['OMLX_BENCH_VOCAB'] = args.vocab
    elif 'OMLX_BENCH_VOCAB' not in os.environ:
        candidate = Path.home() / '.omlx' / 'models' / args.model / 'tiktoken.model'
        if candidate.is_file():
            os.environ['OMLX_BENCH_VOCAB'] = str(candidate)
    if args.log_file:
        os.environ['OMLX_BENCH_LOG'] = args.log_file
    api=Bench(args)
    for section in args.sections.split(','):
        if section=='long':
            from longbench import ladder
            probe(api,'before-ladder')
            ladder(api)
            probe(api,'after-ladder')
        elif section=='ab':
            from mtpbench import ab
            ab(api, rounds=args.ab_rounds)
        elif section in ('sampling','vision','anthropic'):
            import cases
            getattr(cases,section)(api)
        else:
            p.error('unknown section ' + section)


if __name__=='__main__':
    main()
