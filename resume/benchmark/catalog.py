"""Build a reproducible catalog inside the benchmark's verified memory database."""
import hashlib
from collections import defaultdict
from io import StringIO
import unicodedata

from django.conf import settings
from django.core.management import call_command
from django.db import connection

from recommender.models import ReviewStatus, Skill, SkillAlias
from recommender.normalization import normalize_label

from .dataset import digest


def canonical_identity(name, uri=None):
    if uri:
        return uri
    return 'catalog:' + hashlib.sha256(unicodedata.normalize('NFC', name).encode()).hexdigest()


def build_catalog(spec):
    if connection.vendor != 'sqlite' or connection.settings_dict['NAME'] != ':memory:':
        raise ValueError('Benchmark requires an isolated in-memory SQLite database.')
    for name, wanted in spec['files'].items():
        data = (settings.BASE_DIR / 'data' / name).read_text(encoding='utf-8-sig')
        if hashlib.sha256(data.encode()).hexdigest() != wanted:
            raise ValueError(f'Frozen catalog input changed: {name}')

    output = StringIO()
    call_command('migrate', verbosity=0, interactive=False)
    call_command('import_data', stdout=output)
    call_command('seed_career_enrichment', stdout=output)
    Skill.objects.bulk_create([Skill(name=name, source_taxonomy='careercoach')
                               for name in spec['fictional_labels']])
    skills = list(Skill.objects.order_by('name').values(
        'name', 'esco_uri', 'quality_status', 'source_taxonomy', 'source_metadata__resume_variations'))
    aliases = list(SkillAlias.objects.filter(kind=SkillAlias.Kind.EXACT, review_status=ReviewStatus.REVIEWED)
                   .order_by('name').values('name', 'skill__name', 'skill__esco_uri', 'review_metadata'))
    if {row['name']: row['skill__name'] for row in aliases} != spec['aliases']:
        raise ValueError('Reviewed benchmark aliases differ from the manifest.')
    lookup = defaultdict(set)
    for row in skills:
        identity = canonical_identity(row['name'], row['esco_uri'])
        lookup[normalize_label(row['name'])].add(identity)
        if row['esco_uri']:
            lookup[normalize_label(row['esco_uri'])].add(identity)
    for row in aliases:
        lookup[normalize_label(row['name'])].add(canonical_identity(row['skill__name'], row['skill__esco_uri']))
    info = {'name': spec['name'], 'input_hashes': spec['files'], 'skills': len(skills),
            'verified_aliases': len(aliases), 'fictional_labels': spec['fictional_labels'],
            'sha256': digest({'skills': skills, 'aliases': aliases})}
    return lookup, info
