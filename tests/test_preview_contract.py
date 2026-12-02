from source_fixture import TOOLS_ROOT
from source_fixture import SDK_ROOT
import importlib.util
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS=SDK_ROOT
sys.path.insert(0,str(TOOLS/'cookbook'))
import preview_workflows as preview
from workflow_fixtures import read_yaml
import mise_entrypoint
from source_fixture import read_source, write_source, dump_source
spec=importlib.util.spec_from_file_location('preview_release',TOOLS_ROOT/'helpers/release.py')
release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)


class PreviewRelationship(unittest.TestCase):
    def setUp(self):
        self.head,self.base='a'*40,'b'*40
        self.environment={'COOKBOOK_PREVIEW_NUMBER':'42','REQUEST_HEAD':self.head,'REQUEST_BASE':self.base,
            'GITHUB_REPOSITORY':'owner/demo','GITHUB_EVENT_NAME':'issue_comment','GITHUB_REF':'refs/heads/main',
            'GITHUB_SHA':self.base,'GITHUB_WORKFLOW_SHA':self.base,
            'GITHUB_WORKFLOW_REF':'owner/demo/.github/workflows/pr-preview.yml@refs/heads/main'}
        self.event={'action':'created','issue':{'number':42,'pull_request':{'url':'fixture'}},
            'comment':{'body':' /preview \n','author_association':'OWNER'}}
        self.request={'number':42,'state':'open','draft':False,'author_association':'OWNER','user':{'login':'owner'},
            'head':{'sha':self.head,'repo':{'full_name':'owner/demo'}},
            'base':{'sha':self.base,'ref':'main','repo':{'full_name':'owner/demo'}}}

    def relationship(self):
        return release.preview_relationship(self.head,self.event,self.environment,lambda *_:self.request)

    def test_comments_and_labeled_target_events_bind_exact_head_base_without_claiming_merge_bytes(self):
        value=self.relationship()
        self.assertEqual(value['head'],self.head)
        self.assertEqual(value['controller_commit'],self.base)
        self.environment['GITHUB_EVENT_NAME']='pull_request_target'
        self.event={'action':'synchronize','pull_request':{'number':42,'head':{'sha':self.head},'labels':[{'name':'preview'}]}}
        self.assertEqual(self.relationship(),value)

    def test_untrusted_event_wrong_workflow_candidate_bytes_and_stale_heads_are_refused(self):
        for key,value in [('GITHUB_EVENT_NAME','pull_request'),('GITHUB_REF','refs/pull/42/merge'),
                          ('GITHUB_WORKFLOW_SHA','c'*40),('REQUEST_HEAD','c'*40),
                          ('GITHUB_WORKFLOW_REF','owner/demo/.github/workflows/other.yml@refs/heads/main')]:
            old=self.environment[key];self.environment[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.relationship()
            self.environment[key]=old
        for path,value in [('head','c'*40),('base','c'*40)]:
            old=self.request[path]['sha'];self.request[path]['sha']=value
            with self.subTest(path=path),self.assertRaisesRegex(ValueError,'stale'):self.relationship()
            self.request[path]['sha']=old
        self.event['comment']['author_association']='CONTRIBUTOR'
        with self.assertRaises(ValueError):self.relationship()

    def test_fork_closed_draft_and_untrusted_author_cannot_gain_publication(self):
        for key,value in [('state','closed'),('draft',True),('author_association','CONTRIBUTOR')]:
            old=self.request[key];self.request[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.relationship()
            self.request[key]=old
        self.request['head']['repo']['full_name']='fork/demo'
        with self.assertRaises(ValueError):self.relationship()

    def test_normal_main_relationship_remains_the_existing_shape(self):
        with patch.dict(os.environ,{'GITHUB_SHA':self.head},clear=True):
            self.assertEqual(release.source_relationship(self.head),dict(source_commit=self.head,
                workflow_commit=self.head,pull_request_head=None,pull_request_base=None,pull_request_merge=None))


class PreviewDeclaration(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix='preview source ')
        self.addCleanup(temporary.cleanup);self.root=Path(temporary.name)
        (self.root/'deploy').mkdir();(self.root/'.github/workflows').mkdir(parents=True)
        self.config={'version':1,'recipe':'react-native','ci':{'runner':'ubuntu-24.04','timeout_minutes':90,'preview_environment':'Preview'},
            'components':{'app':{'preview_environment':{'EXPO_PUBLIC_API_URL':'/api'},
                'preview_variables':{'EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY':'COOKBOOK_PREVIEW_CLERK_KEY'}}},
            'artifacts':{},'preview':{'definition':'deploy/preview.toml'}}
        self.config['tests']={'unit':[{'runner':'python','path':'tests/check.py'}]}
        (self.root/'tests').mkdir()
        (self.root/'tests/check.py').write_text('raise RuntimeError("source inspection must not execute")\n')
        self.data={'version':1,'project':'demo','komizo_ref':'c'*40,'ttl_seconds':259200,
            'runner':'ubuntu-24.04','up_timeout_minutes':35,'down_timeout_minutes':10,'publish_timeout_minutes':10,
            'origin_variables':{'ALLOWED_ORIGINS':['app','api'],'CLERK_AUTHORIZED_PARTIES':['app']},
            'health_paths':{'app':'/','api':'/readyz'},'secrets':['CLERK_SECRET_KEY']}
        self.definition={'project':'demo','image_base':'ghcr.io/owner/demo','tests':['lint','unit','security','integration','e2e'],
            'inputs':{'images':['ghcr.io/owner/demo-'+name+':{revision}' for name in ['api','postgres']]}}
        self.backend=True
        self.write()

    def write(self):
        write_source(self.root/'deploy/preview.toml', self.data)
        workload={'services':{'api':{'artifact':'api'}} if self.backend else {},'jobs':{},'assets':{'web':{'artifact':'web','serving':{}}},
            'networks':{},'volumes':{},'readiness':[{'url':'https://app.example.test/','status':200}],
            'routes':[{'host':'app.example.test','path':'/','target':{'kind':'asset','name':'web'}}]}
        if self.backend:
            workload['routes'].insert(0,{'host':'app.example.test','path':'/api/*','strip_prefix':True,
                'target':{'kind':'service','name':'api','port':8080}})
            workload['routes'].append({'host':'api.example.test','path':'/','target':{'kind':'service','name':'api','port':8080}})
        write_source(self.root/'deploy/application.toml',{'kind':'komizo.application','version':1,'application':'demo','workload':workload})

        raw=dump_source(self.config).encode()
        (self.root/'cookbook.toml').write_bytes(raw)
        (self.root/'mise.toml').write_text(mise_entrypoint.render('[tools]\npython="3.13.11"\n',
            'd'*40,self.config['recipe'],raw,['lint','unit','security'],[]))

    def declaration(self):
        with patch.object(preview.images,'definition',return_value=self.definition):
            return preview.declaration(self.root,self.config)

    def test_public_api_preview_has_one_origin_and_no_development_credentials(self):
        self.data.update(public_same_origin_api=True, origin_variables={}, secrets=[])
        self.config['ci']['single_job'] = True
        self.config['components']['app'].pop('preview_variables')
        self.config['lint'] = {'auth_policy': 'tests/auth.toml'}
        policy = self.root / 'tests/auth.toml'
        write_source(policy, {'provider': 'none', 'api': True})
        self.write()
        source = self.root / 'deploy/application.toml'
        app = read_source(source)
        with self.assertRaisesRegex(ValueError, 'credential-free, same-origin'):
            self.declaration()
        app['workload']['routes'].pop()
        write_source(source, app)
        declaration = self.declaration()
        self.assertTrue(declaration['backend'])
        self.assertEqual(declaration['secrets'], [])
        self.assertEqual(declaration['origin_layout'], 'resolved')
        for changed in [{'provider': 'none', 'api': False}, {'provider': 'clerk', 'api': True}]:
            write_source(policy, changed)
            with self.subTest(policy=changed), self.assertRaisesRegex(ValueError, 'credential-free, same-origin'):
                self.declaration()
        write_source(policy, {'provider': 'none', 'api': True})
        app['workload']['services']['api']['environment_files'] = ['runtime']
        write_source(source, app)
        with self.assertRaisesRegex(ValueError, 'credential-free, same-origin'):
            self.declaration()

    def runtime_bootstrap(self):
        app=self.config['components']['app']
        app.pop('preview_variables')
        app['runtime_public_bootstrap']={'path':'/app/v1/public-config','field':'clerk_publishable_key'}
        self.write()
        path=self.root/'deploy/application.toml';workload=read_source(path)
        workload['workload']['services']['api']['environment_files']=['runtime']
        write_source(path,workload)
        return workload

    def test_runtime_public_bootstrap_loads_actual_closed_source_and_keeps_authority_split(self):
        import configuration
        self.runtime_bootstrap()
        before=(self.root/'cookbook.toml').read_bytes()
        actual=configuration.load(self.root)
        self.assertEqual(actual['components']['app']['runtime_public_bootstrap'],
            {'path':'/app/v1/public-config','field':'clerk_publishable_key'})
        with patch.object(preview.images,'definition',return_value=self.definition):
            value=preview.declaration(self.root,actual)
            body=preview.workflow_files(self.root,'d'*40,actual)['.github/workflows/pr-preview.yml']
        self.assertEqual(value['secrets'],['CLERK_SECRET_KEY'])
        self.assertEqual(value['origin_variables'],self.data['origin_variables'])
        self.assertEqual(value['up_timeout_minutes'],35)
        full=body.split('  full:\n',1)[1].split('  publish:\n',1)[0]
        self.assertNotIn('secrets:',full)
        self.assertIn('      preview-environment: Preview\n',full)
        self.assertIn('      mode: full\n',full)
        self.assertIn('/build-and-test-host.yml@',full)
        self.assertNotIn('EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY',body)
        self.assertEqual((self.root/'cookbook.toml').read_bytes(),before)

    def test_runtime_public_bootstrap_requires_explicit_exact_protocol_not_an_empty_compiler_map(self):
        import configuration
        app=self.config['components']['app']
        app.pop('preview_variables')
        self.write()
        with self.assertRaisesRegex(ValueError,'explicit compiler or runtime'):
            self.declaration()
        for value in [{},[],True,{'path':'https://elsewhere.invalid','field':'clerk_publishable_key'},
                {'path':'/app/v1/public-config','field':'clerk_secret_key'},
                {'path':'/app/v1/public-config','field':'clerk_publishable_key','command':'run'}]:
            app['runtime_public_bootstrap']=value;self.write()
            with self.subTest(value=value),self.assertRaisesRegex(ValueError,'closed supported React DTO'):
                configuration.load(self.root)

    def test_runtime_public_bootstrap_refuses_compiler_carriers_in_every_declared_build_variant(self):
        import configuration
        self.runtime_bootstrap();app=self.config['components']['app']
        for field in ['environment','preview_environment','preview_variables','fixture_exports']:
            original=copy.deepcopy(app.get(field))
            if field=='fixture_exports':
                app[field]=[{'output':'fixture','environment':{'EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY':'fixture-public-key'}}]
            else:app.setdefault(field,{})['EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY']='fixture-public-key'
            self.write()
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'compiler'):
                configuration.load(self.root)
            if original is None:app.pop(field)
            else:app[field]=original

    def test_runtime_public_bootstrap_requires_protected_key_alias_and_one_stripped_same_origin_route(self):
        original=self.runtime_bootstrap();path=self.root/'deploy/application.toml'
        mutations=[lambda w:w['services']['api'].pop('environment_files'),
            lambda w:w['services']['api'].update(environment_files=[]),
            lambda w:w['services']['api'].update(environment_files=['../runtime']),
            lambda w:w['services']['api'].update(environment={'CLERK_PUBLISHABLE_KEY':'fixture-public-key'}),
            lambda w:w['services']['api'].update(environment={'CLERK_SECRET_KEY':'fixture-secret'}),
            lambda w:w['routes'][0].update(strip_prefix=False),
            lambda w:w['routes'][0].update(host='elsewhere.example.test'),
            lambda w:w['routes'][0].update(target={'kind':'asset','name':'web'}),
            lambda w:w['routes'].insert(0,copy.deepcopy(w['routes'][0]))]
        for mutation in mutations:
            value=copy.deepcopy(original);mutation(value['workload']);write_source(path,value)
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):self.declaration()
        write_source(path,original)
        for value in ['', 'https://api.production.invalid']:
            self.config['components']['app']['preview_environment']['EXPO_PUBLIC_API_URL']=value
            with self.subTest(origin=value),self.assertRaises(ValueError):self.declaration()

    def test_runtime_public_bootstrap_retains_preview_identity_origin_secret_and_provider_refusals(self):
        self.runtime_bootstrap()
        for key,value in [('secrets',[]),('environment',{'CLERK_PUBLISHABLE_KEY':'override'}),
                ('clerk_urls',{'CLERK_ISSUER':'command'}),('origin_variables',{}),
                ('origin_layout','resolved')]:
            old=self.data.get(key);self.data[key]=value
            write_source(self.root/'deploy/preview.toml',self.data)
            with self.subTest(key=key),self.assertRaises(ValueError):self.declaration()
            if old is None:self.data.pop(key)
            else:self.data[key]=old
        write_source(self.root/'deploy/preview.toml',self.data)
        self.config['ci']['preview_environment']='production'
        with self.assertRaises(ValueError):self.declaration()
        self.config['ci']['preview_environment']='Preview'
        self.config['recipe']='godot-game'
        with self.assertRaisesRegex(ValueError,'closed supported React DTO'):self.declaration()

    def test_frontend_api_base_requires_its_authored_route_without_inventing_strip_semantics(self):
        path=self.root/'deploy/application.toml';original=read_source(path)
        for mutate in [lambda routes:routes.pop(0),lambda routes:routes[0].update(host='elsewhere.example.test'),
                lambda routes:routes[0].update(path='/other/*'),
                lambda routes:routes[0].update(target={'kind':'asset','name':'web'})]:
            changed=copy.deepcopy(original);mutate(changed['workload']['routes']);write_source(path,changed)
            with self.subTest(mutate=mutate),self.assertRaisesRegex(ValueError,'explicit app-host /api'):
                self.declaration()
        original['workload']['routes'][0]['strip_prefix']=False;write_source(path,original)
        self.assertTrue(self.declaration()['backend'])

    def test_native_effect_data_has_no_commands_unbounded_credentials_or_production_origin_override(self):
        self.assertEqual(self.declaration()['shipping_components'],['api','postgres'])
        for key,value in [('components',['other']),('secrets',['CLERK_SECRET_KEY','DATABASE_PASSWORD']),
                          ('environment',{'ALLOWED_ORIGINS':'https://fixed.invalid'}),
                          ('environment',{'GH_TOKEN':'override'}),('up_timeout_minutes',36),
                          ('commands',['true']),('health_paths',{'app':'/','api':'/readyz?token=leak'})]:
            old=self.data.get(key);self.data[key]=value;self.write()
            with self.subTest(key=key),self.assertRaises(ValueError):self.declaration()
            if old is None:self.data.pop(key)
            else:self.data[key]=old
            self.write()

    def test_static_godot_preview_has_readonly_full_source_proof_and_no_tenant_settings(self):
        self.config['recipe']='godot-game'
        self.config['ci'].pop('preview_environment')
        self.backend=False;self.definition['inputs']['images']=[]
        self.data.update(origin_variables={},health_paths={'app':'/'},secrets=[])
        self.write()
        value=self.declaration()
        self.assertFalse(value['backend'])
        self.assertEqual(value['origin_layout'],'resolved')
        self.assertEqual(value['secrets'],[])
        with patch.object(preview.images,'definition',return_value=self.definition):
            body=preview.workflow_files(self.root,'d'*40,self.config)['.github/workflows/pr-preview.yml']
        self.assertIn('/build-and-test-godot.yml@',body)
        self.assertNotIn('      recipe:',body)
        self.assertIn('preview-number:',body)
        self.assertNotIn('secrets.CLERK_SECRET_KEY',body)
        self.assertNotIn('preview-public-key:',body)

    def test_backend_godot_keeps_readonly_preview_configuration_and_original_host_deadlines(self):
        self.config['recipe']='godot-game'
        self.config['ci'].pop('preview_environment')
        self.config['ci']['timeout_minutes']=45
        self.data.update(up_timeout_minutes=25,down_timeout_minutes=25,
            clerk_urls={'CLERK_ISSUER':'issuer','CLERK_JWKS_URL':'jwks'})
        self.write()
        self.assertEqual(self.declaration()['clerk_urls'],self.data['clerk_urls'])
        with patch.object(preview.images,'definition',return_value=self.definition):
            body=preview.workflow_files(self.root,'d'*40,self.config)['.github/workflows/pr-preview.yml']
        full=body.split('  full:\n',1)[1].split('  publish:\n',1)[0]
        self.assertIn('      preview-public-key: true\n',full)
        self.assertIn('      timeout-minutes: 45\n',full)
        self.assertNotIn('secrets:',full)
        for action in ['up','down']:
            self.assertIn('      timeout-minutes: 25\n',body.split('  '+action+':\n',1)[1])
        self.data['down_timeout_minutes']=36;self.write()
        with self.assertRaises(ValueError):self.declaration()

    def test_derived_provider_urls_are_closed_development_carriers(self):
        for value in [{'CLERK_ISSUER':'command'}, {'OTHER':'issuer'}, {'CLERK_ISSUER':[]}, []]:
            self.data['clerk_urls']=value;self.write()
            with self.subTest(value=value),self.assertRaises(ValueError):self.declaration()
        self.data['clerk_urls']={'CLERK_ISSUER':'issuer'}
        self.data['environment']={'CLERK_ISSUER':'https://fixed.invalid'};self.write()
        with self.assertRaises(ValueError):self.declaration()
        self.backend=False;self.definition['inputs']['images']=[]
        self.data.update(secrets=[],origin_variables={},health_paths={'app':'/'},environment={})
        self.write()
        with self.assertRaises(ValueError):self.declaration()

    def test_godot_preview_public_key_is_opt_in_and_waits_for_the_trusted_controller_plan(self):
        worker=(TOOLS/'.github/workflows/build-and-test-godot.yml').read_text()
        build=worker.split('  build:\n',1)[1].split('  units:\n',1)[0]
        self.assertIn('    needs: plan\n',build)
        self.assertIn("inputs.preview-public-key && inputs.preview-number != '' && inputs.preview-environment == 'Preview'",build)
        self.assertIn('vars.CLERK_PUBLISHABLE_KEY',build)
        self.assertNotIn('secrets.',build)
        self.assertIn('"$GITHUB_WORKFLOW_REF" == "$GITHUB_REPOSITORY/.github/workflows/pr-preview.yml@refs/heads/main"',worker)
        self.assertIn('if [[ "$PREVIEW_PUBLIC_KEY" == true ]]; then [[ -n "$COOKBOOK_PREVIEW_NUMBER" ]]; fi',worker)
        for name in ['build-and-test-recipe.yml','build-and-test-godot.yml']:
            self.assertIn('      preview-public-key:\n        type: boolean\n        default: false\n',
                (TOOLS/'.github/workflows'/name).read_text())

    def single(self, **changes):
        self.config['ci']['single_job'] = True
        self.data.update(changes);self.write()
        with patch.object(preview.images,'definition',return_value=self.definition):
            return preview.workflow_files(self.root,'d'*40,self.config)['.github/workflows/pr-preview.yml']

    def test_single_job_preview_caller_is_one_manual_reusable_job(self):
        self.assertEqual(self.single(ttl_seconds=14400),"""# Generated cookbook caller. Change native Preview data and regenerate.
name: PR preview
run-name: "Preview ${{ inputs.action }} · #${{ inputs.pr }}"
'on':
  workflow_dispatch:
    inputs:
      pr:
        description: Pull request number
        type: string
        required: true
      action:
        type: choice
        options: [up, down]
        default: up
permissions: {}
jobs:
  preview:
    name: Preview
    uses: nicodes/komizo-actions/.github/workflows/preview.yml@""" + 'c'*40 + """
    permissions:
      contents: read
      actions: read
      pull-requests: write
      packages: write
      attestations: read
      id-token: write
    with:
      cookbook-ref: """ + 'd'*40 + """
      komizo-ref: """ + 'c'*40 + """
      declaration: "deploy/preview.toml"
      runner: ubuntu-24.04
      timeout-minutes: 135
      deploy-timeout-minutes: 45
      step-timeouts: "{\\"build\\": 90, \\"checkout\\": 5, \\"deploy\\": 35, \\"prepare\\": 20, \\"publish\\": 10, \\"test\\": 90}"
    secrets:
      KOMIZO_DEPLOY_KEY: ${{ secrets.KOMIZO_DEPLOY_KEY }}
      DISCORD_WEBHOOK_URL: ${{ secrets.DISCORD_WEBHOOK_URL }}
""")

    # Interface of the reusable Preview workflow, read from nicodes/komizo-actions
    # at commit 89d0efbfd085dc1107fd782672b587f322c0909a (.github/workflows/preview.yml).
    # This repository cannot read that sibling in CI, so a change there needs these lists updated.
    PREVIEW_INPUTS = {'cookbook-ref','komizo-ref','declaration','runner','timeout-minutes','deploy-timeout-minutes',
        'step-timeouts','notify','preview-clerk-key'}
    PREVIEW_REQUIRED = {'cookbook-ref','komizo-ref','declaration','runner','timeout-minutes','deploy-timeout-minutes','step-timeouts'}
    PREVIEW_SECRETS = {'KOMIZO_DEPLOY_KEY','DISCORD_WEBHOOK_URL'}
    PREVIEW_STEP_TIMEOUTS = {'plan','checkout','setup','connect','prepare','build','test','publish','download','deploy',
        'readiness','report','finish','notify'}

    def test_single_job_preview_caller_matches_the_reusable_workflow_interface(self):
        workflow=read_yaml(self.single())
        job=workflow['jobs']['preview']
        self.assertEqual(set(workflow['jobs']),{'preview'})
        self.assertEqual(set(workflow['on']),{'workflow_dispatch'})
        self.assertEqual(set(workflow['on']['workflow_dispatch']['inputs']),{'pr','action'})
        self.assertTrue(job['uses'].startswith('nicodes/komizo-actions/.github/workflows/preview.yml@'))
        self.assertLessEqual(set(job['with']),self.PREVIEW_INPUTS)
        self.assertLessEqual(self.PREVIEW_REQUIRED,set(job['with']))
        self.assertLessEqual(set(job['secrets']),self.PREVIEW_SECRETS);self.assertIn('KOMIZO_DEPLOY_KEY',job['secrets'])
        self.assertLessEqual(set(json.loads(job['with']['step-timeouts'])),self.PREVIEW_STEP_TIMEOUTS)
        self.assertEqual(set(job['permissions']),{'contents','actions','pull-requests','packages','attestations','id-token'})

    def test_single_job_preview_deadlines_follow_declaration_and_cap(self):
        job=read_yaml(self.single(up_timeout_minutes=20,down_timeout_minutes=30,publish_timeout_minutes=100,
            validation_timeout_minutes=180))['jobs']['preview']['with']
        self.assertEqual((job['timeout-minutes'],job['deploy-timeout-minutes']),(310,130))
        steps=json.loads(job['step-timeouts']);self.assertEqual((steps['deploy'],steps['publish']),(30,100))
        job=read_yaml(self.single(up_timeout_minutes=35,down_timeout_minutes=35,publish_timeout_minutes=180,
            validation_timeout_minutes=180))['jobs']['preview']['with']
        self.assertEqual((job['timeout-minutes'],job['deploy-timeout-minutes']),(360,215))

    def test_single_job_preview_refuses_split_runners(self):
        with self.assertRaisesRegex(ValueError,'one runner'):
            self.single(publish_runner='other-runner')

    def test_single_job_preview_with_handoff_is_one_file_with_two_exclusive_jobs(self):
        body=self.single(handoff={'actions_ref':'e'*40,'runner':'blacksmith-2vcpu-ubuntu-2404','openrouter':True})
        workflow=read_yaml(body)
        inputs=workflow['on']['workflow_dispatch']['inputs']
        self.assertEqual(set(inputs),{'pr','action','environment','request_id','public_key','secret_names','variable_names'})
        for name in ('pr','request_id','public_key'):
            self.assertFalse(inputs[name].get('required',False),name);self.assertEqual(inputs[name]['default'],'')
        self.assertEqual(set(workflow['jobs']),{'preview','handoff'})
        self.assertEqual(workflow['jobs']['preview']['if'],"inputs.request_id == '' && inputs.pr != ''")
        self.assertIn("inputs.request_id != ''",workflow['jobs']['handoff']['if'])
        self.assertIn("inputs.environment == 'Preview'",workflow['jobs']['handoff']['if'])
        self.assertEqual(set(workflow['jobs']['preview']['permissions']),{'contents','actions','pull-requests','packages','attestations','id-token'})
        self.assertEqual(workflow['jobs']['handoff']['permissions'],{'contents':'read','attestations':'read'})
        self.assertEqual(workflow['jobs']['handoff']['steps'][0]['uses'],'nicodes/ghenv-actions@'+'e'*40)
        self.assertIn('openrouter',body.lower())
        self.assertIn('run-name: "${{ inputs.request_id != \'\' && format(\'Preview handoff · {0}\', inputs.request_id) '
            '|| format(\'Preview {0} · #{1}\', inputs.action, inputs.pr) }}"\n',body.replace("'",'\''))
        # The manual job is otherwise identical to the preview-only output.
        plain=read_yaml(self.single_without_handoff())
        self.assertEqual({k:v for k,v in workflow['jobs']['preview'].items() if k!='if'},plain['jobs']['preview'])

    def single_without_handoff(self):
        self.data.pop('handoff',None);return self.single()

    def test_single_job_handoff_only_preview_is_unchanged_by_the_flag(self):
        config=dict(self.config,preview={'handoff':{'actions_ref':'e'*40,'runner':'ubuntu-24.04'}})
        before=preview.workflow_files(self.root,'d'*40,config)
        config['ci']=dict(config['ci'],single_job=True)
        self.assertEqual(preview.workflow_files(self.root,'d'*40,config),before)
        self.assertEqual(set(read_yaml(before['.github/workflows/pr-preview.yml'])['jobs']),{'handoff'})

    def test_without_the_flag_preview_caller_keeps_its_legacy_shape(self):
        with patch.object(preview.images,'definition',return_value=self.definition):
            before=preview.workflow_files(self.root,'d'*40,self.config)
            self.config['ci']['single_job']=False
            self.assertEqual(preview.workflow_files(self.root,'d'*40,self.config),before)
        self.assertIn('  pull_request_target:',before['.github/workflows/pr-preview.yml'])

    def test_preview_lifetime_of_four_hours_is_accepted(self):
        self.data['ttl_seconds']=14400;self.write()
        self.assertEqual(self.declaration()['ttl_seconds'],14400)

    def test_generated_controller_keeps_authority_split_and_down_independent(self):
        with patch.object(preview.images,'definition',return_value=self.definition):
            body=preview.workflow_files(self.root,'d'*40,self.config)['.github/workflows/pr-preview.yml']
            (self.root/'.github/workflows/pr-preview.yml').write_text(body)
            self.assertTrue(preview.auth_contract(self.root,self.config)['present'])
            body=body.replace('      mode: full','      mode: fast')
            (self.root/'.github/workflows/pr-preview.yml').write_text(body)
            with self.assertRaisesRegex(ValueError,'reviewed'):preview.auth_contract(self.root,self.config)
        self.assertIn('  pull_request_target:',body)
        self.assertNotIn('  pull_request:',body)
        full=body.split('  full:\n',1)[1].split('  publish:\n',1)[0]
        self.assertNotIn('secrets:',full)
        self.assertNotIn('packages: write',full)
        self.assertIn('preview-number:',full)
        self.assertIn('    needs: request',body.split('  down:\n',1)[1])
        self.assertNotIn('secrets.CLERK_SECRET_KEY',body)
        self.assertNotIn('secrets.OPENROUTER_API_KEY',body)
        self.assertIn('preview-noop-',body)

    def test_preview_request_uses_the_same_selected_CI_runner_as_validation(self):
        self.config['ci']['runner'] = 'blacksmith-4vcpu-ubuntu-2404'
        with patch.object(preview.images,'definition',return_value=self.definition):
            body = preview.workflow_files(self.root,'d'*40,self.config)['.github/workflows/pr-preview.yml']
        request, full = body.split('  full:\n',1)
        self.assertIn('      runner: blacksmith-4vcpu-ubuntu-2404\n',request)
        self.assertIn('      runner: blacksmith-4vcpu-ubuntu-2404\n',full.split('  publish:\n',1)[0])

    def test_consolidated_handoff_only_receives_test_credentials_on_manual_main_dispatch(self):
        settings = {'actions_ref': 'e' * 40, 'runner': 'blacksmith-2vcpu-ubuntu-2404'}
        for openrouter in (False, True):
            self.data['handoff'] = {**settings, 'openrouter': openrouter}
            self.write()
            with patch.object(preview.images, 'definition', return_value=self.definition):
                body = preview.workflow_files(self.root, 'd' * 40, self.config)['.github/workflows/pr-preview.yml']
            controller, handoff = body.split('  handoff:\n', 1)
            self.assertIn('  workflow_dispatch:\n', controller)
            self.assertIn('        options: [Preview]', controller)
            self.assertNotIn('secrets.CLERK_SECRET_KEY', controller)
            self.assertNotIn('secrets.OPENROUTER_API_KEY', controller)
            self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", handoff)
            self.assertIn("startsWith(secrets.CLERK_SECRET_KEY, 'sk_test_')", handoff)
            self.assertIn("startsWith(vars.CLERK_PUBLISHABLE_KEY, 'pk_test_')", handoff)
            self.assertNotIn('uses: actions/checkout', handoff)
            self.assertNotIn('id-token: write', handoff)
            self.assertIn('uses: nicodes/ghenv-actions@' + 'e' * 40, handoff)
            self.assertEqual('secrets.OPENROUTER_API_KEY' in handoff, openrouter)
            template = handoff.split("format('", 1)[1].split("', toJSON", 1)[0]
            arguments = ['"owner/demo"', '"sk_test_fixture"']
            if openrouter:
                arguments.append('"fixture"')
            arguments.append('"pk_test_fixture"')
            self.assertEqual(json.loads(template.format(*arguments))['repository'], 'owner/demo')

    def test_undeclared_preview_refuses_unmanaged_controller_but_allows_handoff(self):
        config = copy.deepcopy(self.config)
        del config['preview']
        handoff = self.root / '.github/workflows/preview-handoff.yml'
        handoff.write_text('name: Preview handoff\n')
        self.assertEqual(preview.auth_contract(self.root, config), {'present': False})
        controller = self.root / '.github/workflows/pr-preview.yml'
        controller.write_text('name: PR preview\n')
        with self.assertRaisesRegex(ValueError, 'requires a declared Preview capability'):
            preview.auth_contract(self.root, config)

    def test_handoff_only_preview_has_no_controller_or_deployment_authority(self):
        config = copy.deepcopy(self.config)
        config['preview'] = {'handoff': {'actions_ref': 'e' * 40, 'runner': 'ubuntu-24.04'}}
        filename = '.github/workflows/pr-preview.yml'
        files = preview.workflow_files(self.root, 'a' * 40, config)
        self.assertEqual(set(files), {filename})
        body = files[filename]
        self.assertIn('workflow_dispatch:', body)
        self.assertIn("github.ref == 'refs/heads/main'", body)
        self.assertIn('environment: Preview', body)
        self.assertNotIn('pull_request_target:', body)
        self.assertNotIn('uses: nicodes/komizo-actions/', body)
        self.assertNotIn('id-token: write', body)

    def test_publication_source_is_never_substituted_with_a_synthetic_merge(self):
        source=TOOLS_ROOT/'helpers/release.py'
        environment=PreviewRelationship();environment.setUp()
        with tempfile.TemporaryDirectory() as directory:
            event=Path(directory)/'event.json';event.write_text(json.dumps(environment.event))
            values=environment.environment|{'GITHUB_EVENT_PATH':str(event)}
            with patch.dict(os.environ,values,clear=True),patch.object(release,'preview_pr',return_value=environment.request):
                relationship=release.source_relationship(environment.head)
                self.assertEqual(relationship['source_commit'],environment.head)
                self.assertEqual(relationship['workflow_commit'],environment.base)
                self.assertIsNone(relationship['pull_request_merge'])


if __name__=='__main__':unittest.main()
