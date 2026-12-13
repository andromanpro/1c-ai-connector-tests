"""Live EDT launch invariants; broken commands fail before a 1C process starts."""
from pathlib import Path
import json
import tempfile, unittest
from unittest.mock import Mock, patch
import edt_yaxunit as edt
import verified_yaxunit as runner
from verification_receipt import VerificationError
from yaxunit_startup_guard import execution_started


class LaunchTests(unittest.TestCase):
    def test_runner_contract_is_read_from_compact_edt_help(self):
        mcp = Mock()
        mcp.api._post.return_value = ({"result": {"tools": [{"name": "edt.help"}]}}, None)
        schema = {"type": "object", "properties": {"project_name": {"type": "string"},
                  "tests": {"type": "array"}, "expected_contexts": {"type": "object"},
                  "allow_all_tests": {"type": "boolean"}}}
        mcp.call.return_value = {"contract": {"inputSchema": schema}}
        edt.Mcp.require_runner(mcp)
        mcp.call.assert_called_once_with("edt.help", {"args": {"action": "contract", "op": "run_yaxunit_tests"}})
        mcp.receipt.record.assert_called_once_with(
            "native-runner-contract", {"tool": "run_yaxunit_tests", "schema": schema})

    def test_edt_inventory_retries_only_recoverable_process_race(self):
        failure = {"status": "error", "error_code": "PROCESS_INSPECTION_FAILED", "recoverable": True}
        processes = {"processes": [{"pid": 123}]}
        mcp = Mock()
        mcp.call.side_effect = [failure, {"status": "ok", "data": processes}]
        with patch.object(edt.time, "sleep"):
            self.assertEqual(edt.edt_process_inventory(mcp), processes)
        self.assertEqual(mcp.call.call_count, 2)

        mcp.reset_mock()
        mcp.call.side_effect = [failure] * 3
        with patch.object(edt.time, "sleep"), self.assertRaises(VerificationError):
            edt.edt_process_inventory(mcp)
        self.assertEqual(mcp.call.call_count, 3)

        mcp.reset_mock()
        mcp.call.side_effect = [{**failure, "recoverable": False}]
        with self.assertRaises(VerificationError):
            edt.edt_process_inventory(mcp)
        self.assertEqual(mcp.call.call_count, 1)

    def test_inventory_recovers_only_after_a_complete_new_read(self):
        def vanished(pid):
            return {"status": "error", "error_code": "PROCESS_INSPECTION_FAILED", "recoverable": True,
                    "message": f"Windows process inventory has no command line for PID {pid}"}

        mcp = Mock()
        failed = [vanished(pid) for pid in (11692, 1656, 23124)]
        live = {"processes": [{"pid": 88}]}
        with patch.object(edt.time, "sleep"), patch("psutil.pid_exists", return_value=False):
            mcp.call.side_effect = failed + [{"status": "ok", "data": live}]
            self.assertEqual(edt.edt_process_inventory(mcp), live)
            self.assertEqual(mcp.call.call_count, 4)
            self.assertTrue(all(call.args == ("get_1c_processes", {}) for call in mcp.call.call_args_list))

            mcp.reset_mock()
            mcp.call.side_effect = [vanished(77)] * 12
            with self.assertRaises(VerificationError):
                edt.edt_process_inventory(mcp)
            self.assertEqual(mcp.call.call_count, 3)

            mcp.reset_mock()
            mcp.call.side_effect = [vanished(pid) for pid in range(10, 22)]
            with self.assertRaises(VerificationError):
                edt.edt_process_inventory(mcp)
            self.assertEqual(mcp.call.call_count, 6)

        with patch.object(edt.time, "sleep"), patch("psutil.pid_exists", return_value=True):
            mcp.reset_mock()
            mcp.call.side_effect = failed + [{"status": "ok", "data": live}]
            with self.assertRaises(VerificationError):
                edt.edt_process_inventory(mcp)
            self.assertEqual(mcp.call.call_count, 3)

    def test_inventory_rechecks_exiting_processes_after_backoff(self):
        failed = [{"status": "error", "error_code": "PROCESS_INSPECTION_FAILED", "recoverable": True,
                   "message": f"Windows process inventory has no command line for PID {pid}"}
                  for pid in (25100, 17224, 26952)]
        mcp = Mock()
        complete = {"processes": [{"pid": 88}]}
        mcp.call.side_effect = failed + [{"status": "ok", "data": complete}]
        # The newest PID is still alive at the instant CIM returns.
        elapsed = []
        with patch.object(edt.time, "sleep", side_effect=elapsed.append), patch(
                "psutil.pid_exists", side_effect=lambda pid: len(elapsed) < 3):
            self.assertEqual(edt.edt_process_inventory(mcp), complete)
        self.assertEqual(mcp.call.call_count, 4)

        # A previous PID remaining alive must also stop the extended retry.
        mcp.reset_mock()
        mcp.call.side_effect = failed + [{"status": "ok", "data": complete}]
        with patch.object(edt.time, "sleep"), patch("psutil.pid_exists", side_effect=lambda pid: pid == 25100):
            with self.assertRaises(VerificationError):
                edt.edt_process_inventory(mcp)
        self.assertEqual(mcp.call.call_count, 3)

    def test_edt_inventory_retries_read_timeout(self):
        timeout = edt.McpReadTimeout("inventory read timed out")
        mcp = Mock()
        mcp.call.side_effect = [timeout, {"data": {"processes": []}}]
        with patch.object(edt.time, "sleep"):
            self.assertEqual(edt.edt_process_inventory(mcp), {"processes": []})
        self.assertEqual(mcp.call.call_count, 2)
        self.assertTrue(all(call.args == ("get_1c_processes", {}) for call in mcp.call.call_args_list))

        mcp.reset_mock()
        mcp.call.side_effect = [timeout] * 3
        with patch.object(edt.time, "sleep"), self.assertRaises(edt.McpReadTimeout):
            edt.edt_process_inventory(mcp)
        self.assertEqual(mcp.call.call_count, 3)

    def test_edt_designer_parent_requires_matching_native_launcher_or_its_bundled_jvm(self):
        launcher = Mock(pid=101)
        launcher.name.return_value = "1cedt.exe"
        launcher.exe.return_value = str(Path.cwd() / "distribution/edt/1cedt.exe")
        worker = Mock(pid=102)
        worker.name.return_value = "javaw.exe"
        worker.exe.return_value = str(Path.cwd() / "distribution/java/bin/javaw.exe")
        worker.parent.return_value = launcher

        self.assertTrue(edt.is_edt_designer_parent(launcher, 101))
        self.assertTrue(edt.is_edt_designer_parent(worker, 102))
        self.assertFalse(edt.is_edt_designer_parent(worker, 103))
        worker.exe.return_value = str(Path.cwd() / "foreign/java/bin/javaw.exe")
        self.assertFalse(edt.is_edt_designer_parent(worker, 102))
        worker.exe.return_value = str(Path.cwd() / "distribution/java/bin/javaw.exe")
        worker.parent.return_value = None
        self.assertFalse(edt.is_edt_designer_parent(worker, 102))

    def test_cli_cache_reset_is_refused_before_native_delivery(self):
        for value in (True, 1, None, 'true'):
            with self.subTest(value=value):
                options = Mock()
                options.plan.read_text.return_value = '{}'
                options.base_config.read_text.return_value = json.dumps({'clear_cache': value})
                with patch.object(edt.Receipt, 'begin') as begin:
                    with self.assertRaisesRegex(VerificationError, 'managed CLI runner'):
                        edt.run_live_edt(options)
                    begin.assert_not_called()

    def test_request_has_no_client_commands_or_file_arguments(self):
        plan={"tests":["Тесты.Проверка"],"test_contexts":{"Тесты.Проверка":"Сервер"}}
        args=edt.runner_arguments("Проект",plan,600)
        self.assertEqual(set(args),{"project_name","tests","expected_contexts","timeout_s","startup_timeout_s"})
        self.assertEqual(args["startup_timeout_s"], 240)
        self.assertEqual(edt.runner_arguments("Проект",plan,32)["startup_timeout_s"], 32)
        self.assertEqual(args["timeout_s"], 600)
        self.assertNotIn("RunUnitTests",repr(args))
        self.assertNotIn("/C",repr(args))

    def test_old_mcp_schema_is_refused_before_launch(self):
        for schema in [{}, {"type":"object","properties":{"filters":{"type":"string"}}}]:
            with self.subTest(schema=schema),self.assertRaises(VerificationError):
                edt.validate_runner_schema(schema)
        edt.validate_runner_schema({"type":"object","properties":{
            "tests":{"type":"array"},"expected_contexts":{"type":"object"},"allow_all_tests":{"type":"boolean"}}})

    def test_duplicate_tests_and_invalid_timeout_are_refused(self):
        plan={"tests":["Тесты.Проверка","Тесты.Проверка"],"test_contexts":{}}
        with self.assertRaises(VerificationError):edt.runner_arguments("Проект",plan,600)
        plan["tests"]=["Тесты.Проверка"]
        for timeout in [0, -1, True, False, 1.5, "600"]:
            with self.subTest(timeout=timeout),self.assertRaises(VerificationError):
                edt.runner_arguments("Проект",plan,timeout)

    def test_credentials_are_removed_from_receipts(self):
        value={'command':['1cv8.exe','/N','owner','/P','private-value'],
               'nested':{'Authorization':'Bearer private-value'}}
        result=edt.sanitize(value)
        self.assertNotIn('private-value',repr(result))
        self.assertNotIn('owner',repr(result))
        self.assertIn('private-value',repr(value))

    def test_timed_out_mutation_is_recorded_and_never_repeated(self):
        mcp=object.__new__(edt.Mcp)
        mcp.number=0;mcp.url='http://localhost';mcp.auth=None;mcp.session='session'
        mcp.api=Mock(_post=Mock(side_effect=TimeoutError));mcp.receipt=Mock()
        with self.assertRaises(edt.McpReadTimeout):
            mcp.call('edt_update_extension',{'extension_project':'Base.Product'})
        mcp.api._post.assert_called_once()
        self.assertEqual(mcp.receipt.record.call_args_list[0].args[0],'edt-001-request')
        self.assertEqual(mcp.receipt.record.call_args_list[-1].args[1]['outcome'],'unknown')
        self.assertFalse(mcp.receipt.record.call_args_list[-1].args[1]['automatically_repeated'])

    def test_timed_out_status_rechecks_same_job_without_second_delivery(self):
        mcp=object.__new__(edt.Mcp)
        mcp.call=Mock(side_effect=[{'status':'dry_run','base_project':'Base'},
            {'state':'RUNNING','job_id':'known-job'},edt.McpReadTimeout('read timeout'),
            {'state':'DONE','job_id':'known-job','result':{'status':'updated','updated':True}}])
        with patch.object(edt.time,'sleep'):
            self.assertTrue(mcp.deliver('Base','Base.Product')['updated'])
        calls=mcp.call.call_args_list
        self.assertEqual([c.args[0] for c in calls],
            ['edt_update_extension','edt_update_extension','update_infobase_status','update_infobase_status'])
        self.assertTrue(calls[0].args[1]['dry_run'])
        self.assertEqual(calls[2].args[1],calls[3].args[1])

    def test_fixture_failure_is_saved_before_validation(self):
        receipt=Mock()
        event={'fixture_error':'synthetic_model_only','body':{'Authorization':'secret-value'}}
        with self.assertRaisesRegex(VerificationError,'Expert fixture failed'):
            edt.check_fixtures(receipt,[],[event],[],[])
        name,details=receipt.record.call_args_list[0].args
        self.assertEqual(name,'fixture-details')
        self.assertEqual(details['expert'][0]['fixture_error'],'synthetic_model_only')
        self.assertNotIn('secret-value',repr(details))

    def test_product_window_and_empty_log_are_not_execution(self):
        for text in ['', 'Открыта форма', 'Инициализация']:
            with self.subTest(text=text):self.assertFalse(execution_started(text))
        self.assertTrue(execution_started('20:09:07.262 [Клиент][INF]: Загрузка тестовых сценариев'))

    def test_missing_execution_has_bounded_cleanup(self):
        process=Mock(poll=Mock(return_value=None),pid=123)
        close=Mock(return_value=0);ticks=iter([0,0,2,3,4])
        with tempfile.TemporaryDirectory() as directory:
            result=runner.wait_for_client(process,Path(directory),600,close,close_grace_s=2,
                     startup_timeout_s=2,clock=lambda:next(ticks),sleep=lambda _:None)
        self.assertEqual(result['state'],'needs_attention')
        self.assertEqual(result['failure_reason'],'test-start-not-observed')
        close.assert_called_once_with(123)
        process.kill.assert_not_called()


class AgentProcessProofTests(unittest.TestCase):
    def setUp(self):
        import socket
        self.config = {'connection': 'Srvr="localhost";Ref="example_test_db";'}
        self.rows = 'session : session-id\napp-id : Designer\nhost : ' + socket.gethostname() + '\n'
        self.target = Mock(pid=123)
        self.target.cmdline.return_value = ['1cv8.exe', 'DESIGNER', '/Slocalhost\\example_test_db', '/AgentMode']
        self.target.create_time.return_value = 1000
        self.parent = Mock(pid=456)
        self.parent.name.return_value = '1cedt.exe'
        self.target.parent.return_value = self.parent
        self.item = {'pid': 123, 'ppid': 456, 'process_type': 'designer_session'}

    def proof(self, items):
        mcp = Mock()
        mcp.call.return_value = {'data': {'processes': items}}
        return edt.edt_agent_provider(mcp, self.config)(self.rows)

    def test_explicit_default_port_matches_local_regression_designer(self):
        self.target.cmdline.return_value = ['1cv8.exe', 'DESIGNER', '/S',
                                             'localhost:1541\\example_test_db', '/AgentMode']
        with patch('psutil.Process', return_value=self.target):
            self.assertEqual(self.proof([self.item])[0]['pid'], 123)

    def test_nondefault_port_is_not_the_verified_local_designer(self):
        self.target.cmdline.return_value = ['1cv8.exe', 'DESIGNER', '/S',
                                             'localhost:1542\\example_test_db', '/AgentMode']
        with patch('psutil.Process', return_value=self.target):
            with self.assertRaisesRegex(VerificationError, 'No unambiguous EDT agent'):
                self.proof([self.item])

    def test_disappeared_foreign_process_does_not_break_target_proof(self):
        import psutil
        foreign = {'pid': 8744, 'ppid': 456, 'process_type': 'designer_session'}
        with patch('psutil.Process', side_effect=[psutil.NoSuchProcess(8744), self.target]):
            result = self.proof([foreign, self.item])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['pid'], 123)
        self.assertTrue(result[0]['native_parent_verified'])

    def test_disappeared_target_is_refused_without_a_proof(self):
        import psutil
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(123)):
            with self.assertRaisesRegex(VerificationError, 'No unambiguous EDT agent'):
                self.proof([self.item])

    def test_disappeared_parent_is_refused_without_a_proof(self):
        import psutil
        self.parent.name.side_effect = psutil.NoSuchProcess(456)
        with patch('psutil.Process', return_value=self.target):
            with self.assertRaisesRegex(VerificationError, 'No unambiguous EDT agent'):
                self.proof([self.item])

    def test_disappeared_target_during_command_read_is_refused(self):
        import psutil
        self.target.cmdline.side_effect = psutil.NoSuchProcess(123)
        with patch('psutil.Process', return_value=self.target):
            with self.assertRaisesRegex(VerificationError, 'No unambiguous EDT agent'):
                self.proof([self.item])

    def test_wrong_parent_and_ambiguous_target_are_still_refused(self):
        self.parent.name.return_value = 'foreign.exe'
        with patch('psutil.Process', return_value=self.target):
            with self.assertRaisesRegex(VerificationError, 'not the current EDT agent'):
                self.proof([self.item])
        self.parent.name.return_value = '1cedt.exe'
        with patch('psutil.Process', return_value=self.target):
            with self.assertRaisesRegex(VerificationError, 'No unambiguous EDT agent'):
                self.proof([self.item, self.item])


if __name__=='__main__':unittest.main()
