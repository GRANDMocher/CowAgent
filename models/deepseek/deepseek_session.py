from models.session_manager import Session, count_message_characters as num_tokens_from_messages


class DeepSeekSession(Session):
    def __init__(self, session_id, system_prompt=None, model="deepseek-flash"):
        super().__init__(session_id, system_prompt)
        self.model = model
        self.reset()

    def calc_tokens(self):
        return num_tokens_from_messages(self.messages, self.model)
