import socket
import unittest
from unittest.mock import patch

from controller import execution_service
from controller.execution_service import DispatchFailure


class TcpDispatchTests(unittest.TestCase):
    def test_dispatch_retries_only_until_a_worker_acknowledges(self):
        payload = {
            "task_id": "retry-check",
            "local_policy": "FCFS",
            "time_quantum": 2.0,
        }
        with patch.object(execution_service, "_configure_worker"), patch.object(
            execution_service.socket,
            "create_connection",
            side_effect=ConnectionRefusedError("worker offline"),
        ) as connect, patch.object(execution_service.time, "sleep"):
            with self.assertRaisesRegex(DispatchFailure, "No acknowledgement after 3 attempts"):
                execution_service._dispatch_tcp("tcp://127.0.0.1:1", payload, lambda _ack: None, lambda _event: None)

        self.assertEqual(connect.call_count, 3)

    def test_dispatch_does_not_retry_after_acknowledgement(self):
        class AckThenDrop:
            def __init__(self):
                self.frames = [b'{"type":"ACK","task_id":"accepted"}\n']

            def readline(self, _limit):
                if self.frames:
                    return self.frames.pop(0)
                raise socket.timeout("worker connection dropped")

        class FakeSocket:
            def __init__(self):
                self.reader = AckThenDrop()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def makefile(self, _mode):
                return self.reader

            def settimeout(self, _timeout):
                return None

            def sendall(self, _payload):
                return None

        payload = {"task_id": "accepted", "local_policy": "FCFS", "time_quantum": 2.0}
        acknowledgements = []
        with patch.object(execution_service, "_configure_worker"), patch.object(
            execution_service.socket, "create_connection", return_value=FakeSocket()
        ) as connect:
            with self.assertRaisesRegex(DispatchFailure, "worker connection dropped"):
                execution_service._dispatch_tcp("tcp://127.0.0.1:1", payload, acknowledgements.append, lambda _event: None)

        self.assertEqual(connect.call_count, 1)
        self.assertEqual(len(acknowledgements), 1)


if __name__ == "__main__":
    unittest.main()
