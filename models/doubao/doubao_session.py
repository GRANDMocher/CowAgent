from models.session_manager import Session
from common import const


class DoubaoSession(Session):
    def __init__(self, session_id, system_prompt=None, model=const.DOUBAO_SEED_2_1_PRO):
        super().__init__(session_id, system_prompt)
        self.model = model
        self.reset()

    def calc_tokens(self):
        return num_tokens_from_messages(self.messages, self.model)


def num_tokens_from_messages(messages, model):
    tokens = 0
    for msg in messages:
        tokens += len(msg["content"])
    return tokens
