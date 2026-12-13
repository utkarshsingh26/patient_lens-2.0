from uuid import UUID

from psycopg.types.json import Jsonb

from ..database import connect


def load_chat_history(patient_id: int) -> list[dict]:
    with connect() as db:
        row = db.execute(
            "SELECT chat_history FROM public.chats WHERE patient_id = %s",
            (patient_id,),
        ).fetchone()
    return row[0] if row else []


def append_chat_turn(patient_id: int, patient_name: str, question: str, answer: str, review_id: UUID):
    turn = Jsonb([{"user": question, "system": answer, "review_id": str(review_id)}])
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


def save_chat_rating(patient_id: int, review_id: UUID, rating: dict) -> bool:
    with connect() as db:
        match = db.execute(
            """SELECT turn.position - 1
               FROM public.chats AS chat
               CROSS JOIN LATERAL jsonb_array_elements(chat.chat_history)
                   WITH ORDINALITY AS turn(value, position)
               WHERE chat.patient_id = %s AND turn.value->>'review_id' = %s
               FOR UPDATE OF chat""",
            (patient_id, str(review_id)),
        ).fetchone()
        if match is None:
            return False
        db.execute(
            """UPDATE public.chats
               SET chat_history = jsonb_set(chat_history, %s::text[], %s),
                   updated_at = now()
               WHERE patient_id = %s""",
            ([str(match[0]), "rating"], Jsonb(rating), patient_id),
        )
    return True
