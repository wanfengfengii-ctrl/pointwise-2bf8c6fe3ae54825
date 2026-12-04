import argparse
from pathlib import Path
from threading import Thread

from back.station_http import serve_station
from tray.desk_http import DeskRequestHandler, PrintHTTPServer, get_peer_json, initialize_desk


class RuntimeDeskHandler(DeskRequestHandler):
    def route(self, db, method, parts, query, data):
        if method == "GET" and parts == ["health"]:
            get_peer_json(self.server.peer, "/orders/1/impressions")
            return {"ready": True}
        return super().route(db, method, parts, query, data)


def main():
    parser = argparse.ArgumentParser(description="Run the booklet desk and back press")
    parser.add_argument("--host", choices=("127.0.0.1",), default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db-dir", type=Path, default=Path("."))
    args = parser.parse_args()
    args.db_dir.mkdir(parents=True, exist_ok=True)
    desk_db = args.db_dir / "desk.sqlite3"
    station_db = args.db_dir / "station.sqlite3"
    initialize_desk(desk_db)
    with serve_station(station_db, "", host=args.host, port=0) as station:
        with PrintHTTPServer((args.host, args.port), RuntimeDeskHandler, desk_db, station.url) as desk:
            station.peer = desk.url
            station_thread = Thread(target=station.serve_forever, kwargs={"poll_interval": 0.05})
            station_thread.start()
            try:
                desk.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                station.shutdown()
                station_thread.join()


if __name__ == "__main__":
    main()
