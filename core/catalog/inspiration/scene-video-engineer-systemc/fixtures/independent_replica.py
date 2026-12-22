# Independent discrete-event replica of SystemC simple_perf.cpp (producer, fifo, consumer).
import heapq, itertools, sys
from collections import deque

def park_miller(seed=1):
    x = seed
    while True:
        x = 16807 * x % 2147483647
        yield x

def simulate(size, initial_order=('P', 'C'), same_time='fifo'):
    rnd = park_miller()
    now = 0
    runnable = deque()
    waiting = {'read': [], 'write': []}
    timed = []
    seq = itertools.count()
    st = dict(num_elements=0, num_read=0, max_used=0, average=0, last_time=0)

    def notify(ev):
        runnable.extend(waiting[ev])
        waiting[ev] = []

    def write():
        if st['num_elements'] == size:
            yield ('event', 'read')
        st['num_elements'] += 1
        notify('write')

    def read():
        st['last_time'] = now
        if st['num_elements'] == 0:
            yield ('event', 'write')
        st['average'] += st['num_elements']
        st['max_used'] = max(st['max_used'], st['num_elements'])
        st['num_read'] += 1
        st['num_elements'] -= 1
        notify('read')

    def producer():
        total = 100000
        while True:
            i = 1 + int(19.0 * next(rnd) / 2147483647)
            for _ in range(i):
                yield from write()
                total -= 1
            if total <= 0:
                break
            yield ('time', 1000)

    def consumer():
        while True:
            yield from read()
            yield ('time', 100)

    procs = {'P': producer(), 'C': consumer()}
    runnable.extend(procs[k] for k in initial_order)
    while True:
        while runnable:
            p = runnable.popleft()
            try:
                kind, arg = next(p)
            except StopIteration:
                continue
            if kind == 'time':
                heapq.heappush(timed, (now + arg, next(seq), p))
            else:
                waiting[arg].append(p)
        if not timed:
            break
        now = timed[0][0]
        batch = []
        while timed and timed[0][0] == now:
            batch.append(heapq.heappop(timed)[2])
        runnable.extend(batch if same_time == 'fifo' else reversed(batch))
    return {'size': size, 'average_depth': st['average'] / st['num_read'], 'max_depth': st['max_used'],
            'num_read': st['num_read'], 'total_time_ns': st['last_time'],
            'transfer_time_ps': st['last_time'] * 1000 / st['num_read']}

if __name__ == '__main__':
    for order in (('P', 'C'), ('C', 'P')):
        for tie in ('fifo', 'reverse'):
            r = simulate(int(sys.argv[1]), order, tie)
            print(order, tie, r)
