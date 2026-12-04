"""Only publicly displayable data enters the draft and SSE snapshot."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from threading import Event, Lock
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError

from rag.models import QuestionDraft
from rag.progress import QuestionCancelled, check_connected, current


def draft_key(user_id, request_id):
    return (QuestionDraft.user_id == user_id, QuestionDraft.request_id == request_id)


def source_metadata(chunk, citation):
    fields = asdict(chunk)
    del fields["content"]
    return jsonable_encoder({"citation": citation, **fields})


class LiveDraft:
    def __init__(self, caller, user_id, request_id, payload, emit):
        self.bind = caller.get_bind()
        self.key = draft_key(user_id, request_id)
        self.attempt_id = uuid4()
        self.match = (*self.key, QuestionDraft.attempt_id == self.attempt_id)
        self.snapshot = {"answer": "", "retrieved_sources": [], "retrieved_web_sources": []}
        self.prefix = ""
        self.emit = emit
        self.lock = Lock()
        # The request guard excludes another active attempt with this identity.
        with Session(self.bind) as session, session.begin():
            session.execute(delete(QuestionDraft).where(*self.key))
            session.add(QuestionDraft(user_id=user_id, request_id=request_id, attempt_id=self.attempt_id,
                                      payload=payload, snapshot=self.snapshot))

    def ensure_active(self):
        with Session(self.bind) as session:
            if session.scalar(select(QuestionDraft.attempt_id).where(*self.match)) is None:
                raise QuestionCancelled()

    def update(self, **changes):
        with self.lock:
            snapshot = {**self.snapshot, **changes}
            if snapshot == self.snapshot:
                self.ensure_active()
                return
            with Session(self.bind) as session, session.begin():
                if not session.execute(update(QuestionDraft).where(*self.match).values(snapshot=snapshot)).rowcount:
                    raise QuestionCancelled()
            self.snapshot = snapshot
            if changes.keys() != {"progress_stage"}:
                self.emit(snapshot)

    def claim(self, session):
        # The DELETE holds the row lock until messages and telemetry commit.
        if not session.execute(delete(QuestionDraft).where(*self.match)).rowcount:
            raise QuestionCancelled()

    def discard(self):
        with Session(self.bind) as session, session.begin():
            session.execute(delete(QuestionDraft).where(*self.match))

    def answer(self, text):
        self.update(answer=self.prefix + text)

    def keep_sections(self, sections):
        self.prefix = "\n\n".join(sections) + ("\n\n" if sections else "")
        self.update(answer=self.prefix.rstrip())

    def found_chunks(self, chunks):
        sources = list(self.snapshot["retrieved_sources"])
        known = {source["chunk_id"] for source in sources}
        for chunk in chunks:
            if str(chunk.chunk_id) not in known:
                sources.append(source_metadata(chunk, len(sources) + 1))
                known.add(str(chunk.chunk_id))
        self.update(retrieved_sources=sources)

    def checked_answer(self, text, chunks, cited):
        self.found_chunks(chunks)
        verified = [source_metadata(chunk, index) for index, chunk in enumerate(chunks, 1) if index in cited]
        self.update(answer=text, sources=verified)

    def found_web(self, source):
        sources = self.snapshot["retrieved_web_sources"]
        if len(sources) < 8 and not any(item["url"] == source.url for item in sources):
            self.update(retrieved_web_sources=[*sources, source.model_dump()])


def live_draft():
    context = current.get()
    return context.draft if context else None


@contextmanager
def cancellable_search(session):
    draft = live_draft()
    if draft is None or session.get_bind().dialect.name != "postgresql":
        yield
        return
    check_connected()
    draft.ensure_active()
    # psycopg supports cancelling a running command from another thread. Keep
    # the connection checked out until the watcher exits so it cannot affect a
    # later operation on a pooled connection.
    connection = session.connection().connection.driver_connection
    disconnected = current.get().cancelled
    done = Event()
    stopped = Event()

    def watch():
        while not done.wait(0.25):
            try:
                if disconnected.is_set():
                    raise QuestionCancelled()
                draft.ensure_active()
            except QuestionCancelled:
                stopped.set()
                connection.cancel_safe(timeout=2)
                return

    with ThreadPoolExecutor(max_workers=1) as pool:
        watcher = pool.submit(watch)
        try:
            yield
        except DBAPIError:
            if stopped.is_set():
                raise QuestionCancelled() from None
            raise
        finally:
            done.set()
            watcher.result()
    if stopped.is_set():
        raise QuestionCancelled()
