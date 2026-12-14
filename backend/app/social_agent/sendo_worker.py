import argparse
import json

from app.social_agent import sendo, sendo_schedule


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-today", action="store_true")
    mode.add_argument("--deliver-approved", action="store_true")
    args = parser.parse_args()
    if args.deliver_approved:
        result = sendo.deliver_next()
    else:
        result = sendo_schedule.operate("start-now" if args.prepare_today else "tick")["post"]
    print(json.dumps({k: result[k] for k in ("id", "status")} if result else {"status": "idle"}))


if __name__ == "__main__":
    main()
