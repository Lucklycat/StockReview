"""HTTP must survive a parent process that stops consuming its log pipes."""
import http.client
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest


ROOT=Path(__file__).resolve().parent.parent
CHILD=r'''
import runpy
from stockreview.server import Handler
original=Handler.route
def route(self,method):
    if self.path=='/__isolated_unexpected_error':
        raise RuntimeError('isolated logging regression: '+'x'*1000)
    return original(self,method)
Handler.route=route
original_dispatch=Handler.dispatch
def dispatch(self,method):
    if self.path=='/__isolated_outer_error':
        raise RuntimeError('isolated socketserver error: '+'x'*1000)
    return original_dispatch(self,method)
Handler.dispatch=dispatch
runpy.run_path('tests/serve_test_app.py',run_name='__main__')
'''


class ServerLoggingTests(unittest.TestCase):
    def boot(self):
        temp=tempfile.TemporaryDirectory(prefix='stockreview-log-test-')
        self.addCleanup(temp.cleanup)
        process=subprocess.Popen([sys.executable,'-u','-c',CHILD],cwd=ROOT,
            env=dict(os.environ,STOCKREVIEW_DATA_DIR=temp.name,PYTHONIOENCODING='utf-8'),
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.addCleanup(self.cleanup_process,process)
        ready=queue.Queue(maxsize=1)
        threading.Thread(target=lambda:ready.put(process.stdout.readline()),daemon=True).start()
        line=ready.get(timeout=15).decode('utf-8').strip()
        self.assertTrue(line.startswith('READY http://127.0.0.1:'),line)
        port=int(line.rsplit(':',1)[1])
        self.assertNotEqual(port,8775)
        # Deliberately never drain stdout/stderr after READY. This is the
        # observed Windows pipe backpressure condition, not a mocked stream.
        return process,port

    @staticmethod
    def cleanup_process(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        for stream in (process.stdin,process.stdout,process.stderr):
            if stream and not stream.closed:
                stream.close()

    def request(self,port,path):
        connection=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
        try:
            connection.request('GET',path)
            response=connection.getresponse()
            return response.status,json.loads(response.read())
        finally:
            connection.close()

    def shutdown(self,process):
        started=time.monotonic()
        process.stdin.close()
        process.wait(timeout=5)
        self.assertEqual(process.returncode,0)
        self.assertLess(time.monotonic()-started,5)

    def test_full_stdout_pipe_does_not_block_health_error_response_or_process_exit(self):
        process,port=self.boot()
        # > 12 KB of ordinary access logs exceed the old ~4 KB Windows pipe.
        for _ in range(350):
            status,body=self.request(port,'/api/health')
            self.assertEqual((status,body['status']),(200,'ok'))
        status,body=self.request(port,'/__isolated_unexpected_error')
        self.assertEqual(status,500)
        self.assertEqual(body['error'],'操作未完成')
        self.assertEqual(self.request(port,'/api/health')[0],200)
        self.shutdown(process)

    def test_full_stderr_pipe_does_not_block_exception_responses_or_process_exit(self):
        process,port=self.boot()
        for _ in range(80):
            status,body=self.request(port,'/__isolated_unexpected_error')
            self.assertEqual(status,500)
            self.assertEqual(body['error'],'操作未完成')
        self.assertEqual(self.request(port,'/api/health')[0],200)
        self.shutdown(process)

    def test_bounded_queue_drops_logs_and_close_never_waits_for_blocked_writer(self):
        from stockreview.server import AsyncServerLog
        entered=threading.Event();release=threading.Event()
        def blocked_writer(message,error):
            entered.set();release.wait(3)
        log=AsyncServerLog(capacity=2,writer=blocked_writer)
        try:
            self.assertTrue(log.emit('first'))
            self.assertTrue(entered.wait(1))
            self.assertTrue(log.emit('second'))
            self.assertTrue(log.emit('third',error=True))
            self.assertFalse(log.emit('queue full'))
            started=time.monotonic();log.close()
            self.assertLess(time.monotonic()-started,.2)
            self.assertFalse(log.emit('closed'))
        finally:
            release.set();log.close();log.thread.join(timeout=1)
        self.assertFalse(log.thread.is_alive())

    def test_socketserver_outer_errors_also_never_block_on_stderr(self):
        process,port=self.boot()
        for _ in range(40):
            with self.assertRaises((http.client.RemoteDisconnected,ConnectionResetError)):
                self.request(port,'/__isolated_outer_error')
        self.assertEqual(self.request(port,'/api/health')[0],200)
        self.shutdown(process)

    def test_failed_bind_cleans_up_without_requiring_initialized_logger(self):
        from stockreview.server import Handler,LocalServer
        server=LocalServer(('127.0.0.1',0),Handler)
        try:
            with self.assertRaises(OSError):
                LocalServer(('127.0.0.1',server.server_port),Handler)
        finally:
            server.server_close()


if __name__=='__main__':
    unittest.main()
