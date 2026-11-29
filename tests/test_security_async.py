from concurrent.futures import Future
from uuid import uuid4

import security


def test_visit_counter_can_be_scheduled_and_polled_without_waiting(monkeypatch):
    class FakeExecutor:
        def __init__(self):
            self.future = Future()
            self.submitted = []

        def submit(self, function, token):
            self.submitted.append((function, token))
            return self.future

    executor = FakeExecutor()
    monkeypatch.setattr(security, "_VISIT_EXECUTOR", executor)
    token = str(uuid4())

    assert security.start_visit_counter_async(token)
    assert executor.submitted == [(security.increment_visit_counter, token)]
    assert security.poll_visit_counter(token) == (False, None)

    executor.future.set_result(246)
    assert security.poll_visit_counter(token) == (True, 246)


def test_failed_background_visit_counter_is_finished_without_retry(monkeypatch):
    class FakeExecutor:
        def __init__(self):
            self.future = Future()

        def submit(self, function, token):
            return self.future

    executor = FakeExecutor()
    monkeypatch.setattr(security, "_VISIT_EXECUTOR", executor)
    token = str(uuid4())

    assert security.start_visit_counter_async(token)
    executor.future.set_result(None)

    assert security.poll_visit_counter(token) == (True, None)
    assert security.poll_visit_counter(token) == (True, None)
