import argparse
import json

from . import clearance_drill, traffic, workloads


STEPS = {'lifecycle':workloads.lifecycle, 'placement':workloads.placement,
         'traffic':traffic.run, 'clearance':clearance_drill.run_clearance}


def main():
    parser = argparse.ArgumentParser(description='Drive the live Spankeel API with synthetic workloads')
    parser.add_argument('workflow', choices=[*STEPS, 'all'])
    args = parser.parse_args()
    plan = list(STEPS) if args.workflow == 'all' else [args.workflow]
    for name in plan:
        print(json.dumps({'workflow':name, **STEPS[name]()}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
