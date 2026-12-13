from psycopg.types.json import Jsonb

from ..database import connect


def load_chat_history(patient_id: int) -> list[dict]:
    with connect() as db:
        row = db.execute(
            "SELECT chat_history FROM public.chats WHERE patient_id = %s",
            (patient_id,),
        ).fetchone()
    return row[0] if row else []


def append_chat_turn(patient_id: int, patient_name: str, question: str, answer: str):
    turn = Jsonb([{"user": question, "system": answer}])
    with connect() as db:
        db.execute(
            """INSERT INTO public.chats AS existing (patient_id, patient_name, chat_history)
               VALUES (%s, %s, %s)
               ON CONFLICT (patient_id) DO UPDATE
               SET patient_name = EXCLUDED.patient_name,
                   chat_history = existing.chat_history || EXCLUDED.chat_history,
                   updated_at = now()""",
            (patient_id, patient_name, turn),
        )
