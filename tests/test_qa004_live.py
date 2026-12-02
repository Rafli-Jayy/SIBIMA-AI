"""QA004 offline tests: real stream adapter with simulated SDK and DB."""
from __future__ import annotations
import json
import os
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, Mock, patch
from contextlib import redirect_stdout
from io import StringIO

from app import session
from app.services.ai_tool_controller import AIToolController
from app.services.gemini_client import GeminiClient, GeminiOptions
from tools import qa004_live as qa


def event(t, **kw):
    return NS(event_type=t, **kw)


def calls(*names):
    events = []
    for i, name in enumerate(names):
        args = {'query': qa.RAG_QUERY} if name == qa.RAG_TOOL else {}
        step = NS(type='function_call', id=f'qa-{i}', name=name, arguments=args)
        events.extend([event('step.start', index=i, step=step),
                       event('step.stop', index=i, step=step)])
    return events + [event('interaction.requires_action', interaction=NS(status='requires_action'))]


def answer(text):
    step = NS(type='model_output', content=[{'type':'text','text':text}])
    return [event('step.start', index=0, step=NS(type='model_output')),
            event('step.delta', index=0, delta=NS(type='text',text=text)),
            event('step.stop', index=0, step=step),
            event('interaction.completed', interaction=NS(status='completed'))]


def account(role):
    return {'id':7,'role':role,'status':'aktif','email_verified':True}


def doc():
    return {'status':'ok','jumlah':1,'hasil':[{
        'document_id':qa.DOCUMENT_IDS[0], 'judul':'Alur Sistem SIBIMA-AI (QA002C)',
        'bagian':'Pendaftaran program bimbel',
        'kutipan':'Pembayaran lunas mengubah menunggu_pembayaran menjadi menunggu, bukan langsung aktif.',
    }]}


class ProbeTests(unittest.TestCase):
    def tearDown(self):
        session.logout()

    def probe(self, role, result, *, rag=None):
        session.set_user(account(role))
        repo = Mock()
        repo.execute.return_value = result
        ctrl = AIToolController(role,repo=repo,rag_tool=rag if rag is not None else False)
        return qa.ProbeController(ctrl, hybrid=rag is not None), repo

    def stream(self, probe, rounds, expected):
        sdk = Mock()
        sdk.interactions.create.side_effect = [iter(x) for x in rounds]
        gemini = GeminiClient(GeminiOptions(api_key='offline'),client=sdk)
        with patch.dict(os.environ, {'DB_NAME':'sibima_db','DB_TARGET':'local'}):
            detail = qa.run_stream(gemini, probe, expected)
        return detail, sdk

    def test_counts_and_no_private_rows(self):
        for role in ('admin','tutor','siswa'):
            result = {'data':[{'siswa_aktif':11, 'nama':'private', 'no_invoice':'secret'}],
                      'jumlah_ditampilkan':1}
            probe, repo = self.probe(role,result)
            value = probe.execute(probe.tool_name,{})
            self.assertNotIn('private',json.dumps(value))
            self.assertNotIn('secret',json.dumps(value))
            self.assertEqual(probe.counts,[11 if role == 'admin' else 1])
            repo.execute.assert_called_once_with(7,role,probe.tool_name,{})

    def test_zero_and_invalid(self):
        self.assertEqual(qa.project_count('siswa',{'data':[],'jumlah_ditampilkan':0}),0)
        for result in ({'data':[],'jumlah_ditampilkan':4},
                       {'data':[{}],'jumlah_ditampilkan':True},
                       {'data':[{}]*21,'jumlah_ditampilkan':21}):
            with self.assertRaises(qa.CheckFailed):
                qa.project_count('siswa',result)

    def test_no_other_tools_or_spoofed_args(self):
        probe, repo = self.probe('siswa',{'data':[],'jumlah_ditampilkan':0})
        self.assertEqual([d['name'] for d in probe.declarations()],['get_my_invoices'])
        with self.assertRaises(PermissionError):
            probe.execute('get_admin_overview',{})
        with self.assertRaises(ValueError):
            probe.execute('get_my_invoices',{'user_id':99})
        repo.execute.assert_not_called()
        session.logout()
        with self.assertRaises(PermissionError):
            probe.execute('get_my_invoices',{})
        repo.execute.assert_not_called()

    def test_sql_count_uses_authenticated_id(self):
        connect = MagicMock()
        conn = connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = (4,)
        self.assertEqual(qa.baseline_count(connect, account('siswa')),4)
        self.assertEqual(conn.execute.call_args.args[1],(7,))
        self.assertIn('e.student_id=%s',conn.execute.call_args.args[0])

    def test_model_rounds_actual_adapter(self):
        probe, _ = self.probe('siswa',{'data':[{'nama':'private'}],'jumlah_ditampilkan':1})
        detail, sdk = self.stream(probe,[calls('get_my_invoices'),answer('QA004=1')],1)
        self.assertIn('2 request API',detail)
        requests = sdk.interactions.create.call_args_list
        self.assertTrue(all(x.kwargs['store'] is False for x in requests))
        self.assertNotIn('private',str(requests[1]))

    def test_admin_stream_and_wrong_count(self):
        probe, _ = self.probe('admin',{'data':[{'siswa_aktif':8}],'jumlah_ditampilkan':1})
        self.stream(probe,[calls('get_admin_overview'),answer('QA004=8')],8)
        probe, _ = self.probe('admin',{'data':[{'siswa_aktif':8}],'jumlah_ditampilkan':1})
        with self.assertRaises(qa.CheckFailed):
            self.stream(probe,[calls('get_admin_overview'),answer('QA004=9')],8)

    def test_no_tool_even_correct_number_fails(self):
        probe, _ = self.probe('tutor',{'data':[],'jumlah_ditampilkan':0})
        with self.assertRaises(qa.CheckFailed):
            self.stream(probe,[answer('QA004=0')],0)

    def test_provider_error_is_redacted(self):
        probe, _ = self.probe('admin',{'data':[{'siswa_aktif':8}]})
        sdk = Mock()
        sdk.interactions.create.side_effect = RuntimeError('HTTP 429 API_KEY_SECRET')
        gemini = GeminiClient(GeminiOptions(api_key='offline'),client=sdk)
        with patch.dict(os.environ, {'DB_NAME':'sibima_db','DB_TARGET':'local'}):
            with self.assertRaises(qa.CheckFailed) as ctx:
                qa.run_stream(gemini,probe,8)
        self.assertNotIn('API_KEY_SECRET',str(ctx.exception))

    def test_hybrid_requires_actual_retrieval(self):
        rag = Mock()
        rag.search.return_value = doc()
        probe, _ = self.probe('admin',{'data':[{'siswa_aktif':8}]},rag=rag)
        with patch.object(session,'verify',return_value=account('admin')):
            detail, sdk = self.stream(probe,[calls('get_admin_overview',qa.RAG_TOOL),
                                             answer('QA004=8; AKTIF=tidak')],8)
        self.assertIn('2 request API',detail)
        rag.search.assert_called_once_with(qa.RAG_QUERY,role='admin')
        self.assertIn('bukan langsung aktif',str(sdk.interactions.create.call_args_list[1]))
        self.assertTrue(probe.documents)

    def test_rag_rejects_unverified_missing_or_irrelevant(self):
        for result in ({'status':'unavailable'}, {'status':'ok','hasil':[]},
                       {'status':'ok','hasil':[{'document_id':'other','kutipan':'bukan langsung aktif'}]},
                       {'status':'ok','hasil':[{'document_id':qa.DOCUMENT_IDS[0],'kutipan':'tidak relevan'}]}):
            with self.assertRaises(qa.CheckFailed):
                qa.verify_rag_result(result)
        self.assertEqual(len(qa.verify_rag_result(doc())),1)

    def test_acl_no_match_required(self):
        rag = Mock()
        rag.search.return_value = {'status':'no_matches','jumlah':0,'hasil':[]}
        self.assertIn('Tutor dan Siswa',qa.check_acl(rag))
        rag.search.return_value=doc()
        with self.assertRaises(qa.CheckFailed):
            qa.check_acl(rag)

    def test_request_limit_and_store(self):
        real = Mock()
        api = qa.LimitedInteractions(real)
        with self.assertRaises(qa.CheckFailed):
            api.create(store=True)
        for _ in range(qa.MAX_REQUESTS):
            api.create(store=False)
        with self.assertRaises(qa.CheckFailed):
            api.create(store=False)
        self.assertEqual(real.create.call_count,qa.MAX_REQUESTS)

    def test_default_has_no_network_or_database(self):
        with patch.object(qa,'connect_factory') as connect, redirect_stdout(StringIO()) as out:
            self.assertEqual(qa.main([]),0)
        connect.assert_not_called()
        self.assertIn('1 LULUS, 0 TEMUAN, 0 ERROR, 1 SKIP',out.getvalue())


if __name__ == '__main__':
    unittest.main()
