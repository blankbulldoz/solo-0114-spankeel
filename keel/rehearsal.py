import argparse
import json

from . import handover, traffic, workloads


STEPS = {'lifecycle':workloads.lifecycle, 'placement':workloads.placement, 'traffic':traffic.run}

# 接班作业分支各自要求一份全新的层架池，必须单独跑并在分支之间重置演练环境，
# 因此不并入从上到下顺序执行的 `all`。
HANDOVER = {
    'handover-a':handover.branch_a,
    'handover-audit-a':lambda:handover.audit('a'),
    'handover-b':handover.branch_b,
    'handover-audit-b':lambda:handover.audit('b'),
}


def main():
    parser = argparse.ArgumentParser(description='Drive the live Spankeel API with synthetic workloads')
    parser.add_argument('workflow', choices=[*STEPS, *HANDOVER, 'all'])
    args = parser.parse_args()
    if args.workflow == 'all':
        plan = STEPS
    elif args.workflow in HANDOVER:
        plan = {args.workflow: HANDOVER[args.workflow]}
    else:
        plan = {args.workflow: STEPS[args.workflow]}
    for name, job in plan.items():
        print(json.dumps({'workflow':name, **job()}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
