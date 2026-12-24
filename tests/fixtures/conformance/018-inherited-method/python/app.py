from base import Base


def register(callback):
    return callback


class Child(Base):
    def run(self):
        self.shared()
        return register(self.shared)
