"""Garuda starter CLI, backed by the shared compiler, service and read model."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import redirect_stdout
from dataclasses import asdict

from garuda.acp.protocol import AcpError
from garuda.context.tags import TagError
from garuda.core.project_identity import ProjectIdentityError
from garuda.flows.engine import FlowStopped
from garuda.interfaces.bg_sessions import BackgroundRefused
from garuda.interfaces.text_fields import render_fields
from garuda.scenarios.catalog import load_catalog, selects_flow
from garuda.scenarios.compile import compile_scenario
from garuda.scenarios.service import RESOLUTION_ERRORS, StarterService
from garuda.scenarios.types import StarterError
from garuda.workspace.confined_acp import ConfinementRefused

TEXT_FIELDS = ('goal', 'requirements', 'exclude', 'constraints', 'feedback', 'current',
               'desired', 'question', 'role', 'variant', 'plan_artifact', 'flow')
RESULT_FIELDS = ('goal', 'constraints', 'requirements', 'exclude', 'approved_scope', 'supplied_sources',
                 'output', 'acceptance_receipts', 'identities', 'artifacts', 'coverage')

#: ``starter run`` help per field; which fields a starter takes is in ``starter show <id>``.
FIELD_HELP = {
    'goal': 'The goal or task (required by build-review, plan-change, run-with-role)',
    'requirements': 'Requirements the work must meet',
    'exclude': 'What is out of scope',
    'constraints': 'Constraints to preserve',
    'feedback': 'Feedback to turn into a plan (required by plan-feedback)',
    'current': 'Current behavior (plan-feedback)',
    'desired': 'Desired behavior (plan-feedback)',
    'question': 'The question to ask (required by ask-role)',
    'role': 'The garuda.yaml role to run as (ask-role, run-with-role)',
    'variant': 'Flow variant (build-review)',
    'plan_artifact': 'A selected plan, as FLOW:STEP:ATTEMPT (build-review, plan-feedback)',
    'flow': 'The flow to run',
}


def add_parser(subparsers):
    parser = subparsers.add_parser('starter', help='Discover, preview and run packaged Garuda starters')
    # Required, but enforced by `main.missing_subcommand`: help on stderr, exit 2.
    commands = parser.add_subparsers(dest='starter_command')
    listing = commands.add_parser('list', help='List starters and configured readiness')
    listing.add_argument('--workspace', default='.')
    listing.add_argument('--json', action='store_true')
    show = commands.add_parser('show', help='Inspect an installed starter')
    show.add_argument('starter_id')
    show.add_argument('--workspace', default='.')
    show.add_argument('--json', action='store_true')
    run = commands.add_parser('run', help='Preview or explicitly start a starter',
                              description='Preview or start a starter. `garuda starter show <id>` '
                              'lists the fields a starter takes; --preview starts nothing.')
    run.add_argument('starter_id', help='A starter from `garuda starter list`')
    run.add_argument('--workspace', default='.', help='The project to run in (default: .)')
    run.add_argument('--json', action='store_true', help='Print the result as JSON')
    run.add_argument('--preview', action='store_true',
                     help='Show the plan, readiness and equivalent command; start nothing')
    run.add_argument('--allow-cross-project-context', action='store_true',
                     help="Allow sources from another project's sessions")
    for field in TEXT_FIELDS:
        run.add_argument('--' + field.replace('_', '-'), help=FIELD_HELP.get(field))
    run.add_argument('--source', action='append',
                     help='A source to attach (repeatable)')
    run.add_argument('--name', help='Name the session (unique in the project)')
    run.add_argument('--isolation', choices=['shared', 'worktree', 'auto'],
                     help='Edit the checkout (shared), a Git worktree, or a worktree only when '
                     'another session is editing (auto)')
    run.add_argument('--bg', action='store_true', default=None,
                     help='Queue the run and return at once')
    run.add_argument('--check', action='append',
                     help='An acceptance check to run after the session (repeatable)')
    result = commands.add_parser('result', help='Read selected session evidence and next action')
    result.add_argument('session')
    result.add_argument('--json', action='store_true')
    result.add_argument('--workspace', default='.')
    result.add_argument('--limit', type=int, default=50)
    result.add_argument('--offset', type=int, default=0)
    example = commands.add_parser('example', help='Materialize the packaged reconnect example')
    example.add_argument('example', choices=['reconnect'])
    example.add_argument('directory')


def _inputs(args):
    inputs = {name: getattr(args, name) for name in TEXT_FIELDS if getattr(args, name) is not None}
    if args.source is not None:
        inputs['sources'] = args.source
    options = {name: getattr(args, name) for name in ('name', 'isolation', 'bg') if getattr(args, name) is not None}
    if args.check is not None:
        options['checks'] = args.check
    if options:
        field = _refuse_unsupported_options(args.starter_id, options)
        inputs[field] = options
    return inputs


#: The `starter run` flag of each execution option.
OPTION_FLAGS = {'name': '--name', 'isolation': '--isolation', 'bg': '--bg', 'checks': '--check'}


def _refuse_unsupported_options(starter_id, options):
    """The starter's execution-options field, after refusing a flag it does not take.

    Named by its flag, with the flags the starter does take, rather than an internal
    field name (``unknown fields: ['options']``). An unknown starter is left to the
    service's own refusal.
    """
    entry = load_catalog().get(starter_id)
    if entry is None:
        return 'options'
    field = next((name for name, spec in entry.fields.items()
                  if spec.get('type') == 'execution-options'), None)
    allowed = entry.launch.get('options', []) if field is not None else []
    refused = [OPTION_FLAGS[name] for name in options if name not in allowed]
    if refused:
        takes = ', '.join(OPTION_FLAGS[name] for name in allowed if name in OPTION_FLAGS)
        raise StarterError('starter.option_unsupported',
                           f"starter {starter_id} does not take {', '.join(refused)}; "
                           + (f"it takes {takes}" if takes else "it takes no execution options")
                           + "; drop it, or run the equivalent garuda command that `--preview` prints without it")
    return field


def render(data, *, as_json=False):
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, list):
        for row in data:
            state = row['readiness']
            print(f"{row['id']:<18} {state['status']:<12} {row['title']}; {state['review_label']}")
        if any(row['readiness']['status'] != 'ready' for row in data):
            print("Run `garuda starter run <id> --preview` to see what a starter needs.")
        return
    if 'plan' in data:
        plan, state = data['plan'], data['readiness']
        print(f"{plan['starter_id']}: {state['status']}; {state['review_label']}")
        print(f"{plan['kind']}: {plan['target']}; flow source: {plan['provenance']['flow_source']}")
        for name, binding in plan['bindings'].items():
            print(f"  {name}: {binding['runtime_id']} / {binding.get('model_id') or 'harness default'}")
        print(f"verification: {state['verification']}; limits: {json.dumps(plan['limits'])}")
        for diagnostic in state['diagnostics']:
            print(f"  {diagnostic['message']} — {diagnostic['fix']}")
        print(render_fields({'sources': plan['sources'], 'checks': plan['checks'], 'options': plan['options']}))
        print(plan['equivalent_command'])
    elif 'coverage' in data:
        state = data['state']
        print(f"session {data['session_id']}: process={state['process']}, work={state['work']}, outcome={state['outcome']}")
        print(f"review: {data.get('review_label', 'unknown')}; verification: {data['verification']['status']}")
        print(render_fields({key: data.get(key) for key in RESULT_FIELDS}))
        action = data['next_action']
        print(f"Next: {action['label']}")
        if action.get('command'):
            print(action['command'])
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


def run(args):
    service = StarterService()
    try:
        if args.starter_command == 'list':
            render(service.list(args.workspace), as_json=args.json)
        elif args.starter_command == 'show':
            entries = load_catalog()
            if args.starter_id not in entries:
                raise StarterError('starter.unknown', 'select an installed starter')
            if selects_flow(entries[args.starter_id]):
                # run-flow is never listed, and only a chosen flow has a readiness.
                render({**asdict(entries[args.starter_id]), 'readiness': None,
                        'readiness_note': 'Readiness depends on the flow you choose: garuda starter run '
                                          f'{args.starter_id} --flow NAME --goal TEXT --preview'},
                       as_json=args.json)
                return 0
            state = next(row['readiness'] for row in service.list(args.workspace) if row['id'] == args.starter_id)
            render({**asdict(entries[args.starter_id]), 'readiness': state}, as_json=args.json)
        elif args.starter_command == 'result':
            render(service.result(args.session, workspace=args.workspace, limit=args.limit, offset=args.offset), as_json=args.json)
        elif args.starter_command == 'example':
            from garuda.scenarios.examples import materialize_reconnect

            render(materialize_reconnect(args.directory))
        elif args.starter_command == 'run':
            inputs = _inputs(args)
            if args.preview:
                render(service.preview(args.starter_id, inputs, args.workspace,
                                       allow_cross_project_context=args.allow_cross_project_context), as_json=args.json)
            else:
                plan = compile_scenario(args.starter_id, inputs, args.workspace, store=service.store,
                                        allow_cross_project_context=args.allow_cross_project_context)
                # Legacy runtime progress goes to stderr in this one-shot CLI;
                # stdout has one result document. No shared service redirects IO.
                with redirect_stdout(sys.stderr):
                    started = asyncio.run(service.start(plan))
                if started['session_id'] is None:
                    render({'error': {'code': 'starter.launch_refused',
                                      'message': 'The existing role executor refused before creating a session.'}}, as_json=args.json)
                    return started['exit_code'] or 2
                data = service.result(started['session_id'])
                render(data, as_json=args.json)
                return started['exit_code']
        return 0
    except (*RESOLUTION_ERRORS, ConfinementRefused, AcpError, TagError, ProjectIdentityError, FlowStopped, BackgroundRefused, ValueError, OSError) as exc:
        from garuda.context.redact import redact_text

        message = redact_text(str(exc))[0]
        if getattr(args, 'json', False):
            print(json.dumps({'error': {'code': getattr(exc, 'code', 'starter.invalid'), 'message': message}}))
        else:
            print(f'Error: {message}', file=sys.stderr)
        return 2
