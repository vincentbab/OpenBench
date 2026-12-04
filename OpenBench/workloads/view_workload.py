# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #
#                                                                             #
#   OpenBench is a chess engine testing framework authored by Andrew Grant.   #
#   <https://github.com/AndyGrant/OpenBench>           <andrew@grantnet.us>   #
#                                                                             #
#   OpenBench is free software: you can redistribute it and/or modify         #
#   it under the terms of the GNU General Public License as published by      #
#   the Free Software Foundation, either version 3 of the License, or         #
#   (at your option) any later version.                                       #
#                                                                             #
#   OpenBench is distributed in the hope that it will be useful,              #
#   but WITHOUT ANY WARRANTY; without even the implied warranty of            #
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the             #
#   GNU General Public License for more details.                              #
#                                                                             #
#   You should have received a copy of the GNU General Public License         #
#   along with this program.  If not, see <http://www.gnu.org/licenses/>.     #
#                                                                             #
# # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # # #

# Module serves a singular purpose, to invoke:
# >>> view_workload(request, workload, type)
#
# A Workload can be a "TEST", which is an SPRT, or FIXED type
# A Workload can be a "TUNE", which is an SPSA tuning session
# A Workload can be a "DATAGEN", which is a Data Generation session

import datetime

from collections import defaultdict

from django.db.models import BooleanField, Count, ExpressionWrapper, F, Max, Q
from django.utils import timezone

import OpenBench.views
import OpenBench.stats
from OpenBench.models import *

def view_workload(request, workload, workload_type):

    assert workload_type in [ 'TEST', 'TUNE', 'DATAGEN' ]

    # The individual per-machine Result rows are never sent with the page; they
    # are fetched on demand via the "Fetch Individual Results" button. The
    # aggregate summary is fetched automatically once the page loads.

    profile  = Profile.objects.filter(user=request.user).first() if request.user.is_authenticated else None
    is_owner = bool(profile and profile.user.username == workload.author)

    data = {
        'workload'    : workload,
        'can_edit'    : bool(profile and (profile.approver or is_owner)),
        'can_approve' : bool(profile and ((profile.approver and not is_owner) or request.user.is_superuser)),
    }

    errors = LogEvent.objects.filter(test_id=workload.id).exclude(machine_id=0)

    if (error_count := errors.count()):

        by_machine = list(errors.values('machine_id').annotate(count=Count('id'), last=Max('created')).order_by('-count')[:10])
        names = dict(Machine.objects.filter(id__in=[row['machine_id'] for row in by_machine]).values_list('id', 'info__machine_name'))

        for row in by_machine:
            row['name'] = names.get(row['machine_id'])

        data['errors'] = {
            'count'      : error_count,
            'machines'   : errors.values('machine_id').distinct().count(),
            'summaries'  : list(errors.values('summary').annotate(count=Count('id')).order_by('-count')[:5]),
            'by_machine' : by_machine,
            'recent'     : list(errors.order_by('-id')[:8]),
        }

    if workload_type == 'TEST':
        data['type']= workload_type
        data['dev_text'] = 'Dev'

    if workload_type == 'TUNE':
        data['type'] = workload_type
        data['dev_text'] = ''

    if workload_type == 'DATAGEN':
        data['type'] = workload_type
        data['dev_text'] = 'Dev'

    return OpenBench.views.render(request, 'workload.html', data)

def fetch_results(workload):

    # One minute prior to now
    target = datetime.datetime.utcnow()
    target = target.replace(tzinfo=timezone.utc)
    target = target - datetime.timedelta(minutes=1)

    # Create `active` field for current machines
    qs = Result.objects.filter(test=workload).select_related('machine__user').annotate(
        active=ExpressionWrapper(
            Q(machine__updated__gte=target) &
            Q(test_id=F('machine__workload')),
            output_field=BooleanField()
        )
    )

    # Drop Results that have played nothing and are no longer active
    qs = qs.filter(Q(games__gt=0) | Q(active=True))

    # Hand back the raw pentanomial buckets; the individual results table is
    # formatted client-side in OpenBench/static/workload_utils.js
    qs = qs.values(
        'machine__id',
        'machine__user__username',
        'games',
        'LL', 'LD', 'DD', 'DW', 'WW',
        'positions',
        'dev_nodes',
        'dev_time',
        'timeloss',
        'crashes',
        'active',
    )

    return list(qs)

def fetch_result_summaries(workload):

    # Aggregate the pentanomial counters across every Result of the workload,
    # grouped three ways: by the User who ran it, and by the reporting Machine's
    # cpu_name and isa_name. We only ever sum penta; the trinomial counts and
    # crash/timeloss/active fields are intentionally left out.
    qs = Result.objects.filter(test=workload).select_related('machine__user')
    qs = qs.values(
        'machine__user__username',
        'machine__info',
        'LL', 'LD', 'DD', 'DW', 'WW',
        'games',
        'positions',
        'dev_nodes',
        'dev_time',
        'dev_time_scaled',
        'base_nodes',
        'base_time',
        'base_time_scaled',
    )

    by_user = defaultdict(lambda: [0, 0, 0, 0, 0])
    by_cpu  = defaultdict(lambda: [0, 0, 0, 0, 0])
    by_isa  = defaultdict(lambda: [0, 0, 0, 0, 0])

    nps_user = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    nps_cpu  = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    nps_isa  = defaultdict(lambda: [0, 0, 0, 0, 0, 0])

    count_user = defaultdict(lambda: [0, 0])
    count_cpu  = defaultdict(lambda: [0, 0])
    count_isa  = defaultdict(lambda: [0, 0])

    selfgen = workload.test_mode == 'DATAGEN' and workload.datagen_mode == 'SELFGEN'

    def accumulate(bucket, key, values):
        total = bucket[key if key else 'Unknown']
        for i in range(len(values)):
            total[i] += values[i]

    for row in qs:
        user  = row['machine__user__username']
        info  = row['machine__info'] or {}
        cpu   = info.get('cpu_name')
        isa   = info.get('isa_name')

        penta = (row['LL'], row['LD'], row['DD'], row['DW'], row['WW'])

        accumulate(by_user, user, penta);
        accumulate(by_cpu,  cpu,  penta);
        accumulate(by_isa,  isa,  penta);

        nodes = (
            row['dev_nodes'], row['dev_time'], row['dev_time_scaled'],
            row['base_nodes'], row['base_time'], row['base_time_scaled']
        )

        accumulate(nps_user, user, nodes)
        accumulate(nps_cpu,  cpu,  nodes)
        accumulate(nps_isa,  isa,  nodes)

        counts = (row['games'], row['positions'])

        accumulate(count_user, user, counts)
        accumulate(count_cpu,  cpu,  counts)
        accumulate(count_isa,  isa,  counts)

    # Turn a { key: penta } bucket into ready-to-display rows: the penta as a
    # single "(a, b, c, d, e)" string, a point-estimate Elo with its symmetric
    # error bar, the pair count, and the share of the grouping's total. Largest
    # contributor comes first.

    def elo_display(penta):
        lower, mu, upper = OpenBench.stats.Elo(penta)
        return '%.2f ± %.2f' % (mu, (upper - lower) / 2)

    def summarize(bucket, nps_stats, count_stats):
        def compute_nps(nodes, time_ms):
            return round((1000 * nodes) / time_ms) if nodes and time_ms else 0

        weight = lambda key: count_stats[key][0] if selfgen else sum(bucket[key])
        total  = sum(weight(key) for key in bucket)

        rows = [{
            'key'             : key,
            'penta'           : '(%d, %d, %d, %d, %d)' % tuple(penta),
            'elo'             : elo_display(penta),
            'pairs'           : sum(penta),
            'games'           : count_stats[key][0],
            'positions'       : count_stats[key][1],
            'percent'         : '%.2f' % (100.0 * weight(key) / total if total else 0.0),
            'dev_nps'         : compute_nps(nps_stats[key][0], nps_stats[key][1]),
            'dev_nps_scaled'  : compute_nps(nps_stats[key][0], nps_stats[key][2]),
            'base_nps'        : compute_nps(nps_stats[key][3], nps_stats[key][4]),
            'base_nps_scaled' : compute_nps(nps_stats[key][3], nps_stats[key][5]),
        } for key, penta in bucket.items()]
        return sorted(rows, key=lambda row: weight(row['key']), reverse=True)

    return {
        'user'     : summarize(by_user, nps_user, count_user),
        'cpu_name' : summarize(by_cpu,  nps_cpu,  count_cpu ),
        'isa_name' : summarize(by_isa,  nps_isa,  count_isa ),
    }
