from internfinder.collectors.base import Collector


class Boom(Collector):
    name = "boom"

    def collect(self, cfg, db):
        raise RuntimeError("source exploded")
