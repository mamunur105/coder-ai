"""The task dependency graph: missing links, cycles, execution order and independent groups."""

import heapq
from collections.abc import Sequence

from coder_ai.agent.schema import PRIORITIES, Task


class DependencyError(ValueError):
    """Raised when tasks cannot be put in a valid order."""


def _key(task: Task) -> tuple[int, int]:
    """Sort by priority, then by task number."""
    return PRIORITIES.index(task.priority), task.number


class DependencyGraph:
    """A directed graph from each task to the tasks it depends on. Nothing is executed."""

    def __init__(self, tasks: Sequence[Task]) -> None:
        """Index the tasks; duplicate IDs keep the first task."""
        self.tasks: dict[str, Task] = {}
        for task in tasks:
            self.tasks.setdefault(task.id, task)

    def missing(self) -> list[tuple[str, str]]:
        """Return (task, dependency) pairs whose dependency does not exist."""
        return [(task.id, dep) for task in self.tasks.values() for dep in task.depends_on
                if dep not in self.tasks]

    def self_dependencies(self) -> list[str]:
        """Return tasks that depend on themselves."""
        return [task.id for task in self.tasks.values() if task.id in task.depends_on]

    def _edges(self, task_id: str) -> list[str]:
        """Return existing dependencies of a task, without self-links."""
        return [dep for dep in self.tasks[task_id].depends_on if dep in self.tasks and dep != task_id]

    def find_cycle(self) -> list[str] | None:
        """Return one dependency cycle as a path like [T1, T2, T1], or None."""
        state: dict[str, int] = {}
        stack: list[str] = []

        def visit(task_id: str) -> list[str] | None:
            """Depth-first search that reports the first back edge."""
            state[task_id] = 1
            stack.append(task_id)
            for dep in self._edges(task_id):
                if state.get(dep) == 1:
                    return stack[stack.index(dep):] + [dep]
                if dep not in state:
                    found = visit(dep)
                    if found:
                        return found
            stack.pop()
            state[task_id] = 2
            return None

        for task_id in sorted(self.tasks, key=lambda name: self.tasks[name].number):
            if task_id not in state:
                found = visit(task_id)
                if found:
                    return found
        return None

    def order(self) -> list[str]:
        """Return a valid execution order: dependencies first, then priority and number."""
        problems = [f"{task} depends on {dep}, which does not exist" for task, dep in self.missing()]
        problems += [f"{task} depends on itself" for task in self.self_dependencies()]
        cycle = self.find_cycle()
        if cycle:
            problems.append("circular dependency: " + " -> ".join(cycle))
        if problems:
            raise DependencyError("; ".join(problems))
        waiting = {task_id: len(set(self._edges(task_id))) for task_id in self.tasks}
        dependents: dict[str, list[str]] = {task_id: [] for task_id in self.tasks}
        for task_id in self.tasks:
            for dep in set(self._edges(task_id)):
                dependents[dep].append(task_id)
        heap = [(_key(self.tasks[name]), name) for name, count in waiting.items() if count == 0]
        heapq.heapify(heap)
        result = []
        while heap:
            _, task_id = heapq.heappop(heap)
            result.append(task_id)
            for follower in dependents[task_id]:
                waiting[follower] -= 1
                if waiting[follower] == 0:
                    heapq.heappush(heap, (_key(self.tasks[follower]), follower))
        return result

    def levels(self) -> list[list[str]]:
        """Return groups of tasks whose dependencies are all in earlier groups.

        Tasks in one group do not depend on each other and could in principle be done
        independently. CODER AI still works through them one at a time.
        """
        depth: dict[str, int] = {}
        for task_id in self.order():
            depth[task_id] = 1 + max((depth[dep] for dep in self._edges(task_id)), default=-1)
        groups: list[list[str]] = [[] for _ in range(max(depth.values(), default=-1) + 1)]
        for task_id in self.order():
            groups[depth[task_id]].append(task_id)
        return groups

    def dependents(self, task_id: str) -> list[str]:
        """Return tasks that depend directly on task_id."""
        return sorted((task.id for task in self.tasks.values() if task_id in task.depends_on
                       and task.id != task_id), key=lambda name: self.tasks[name].number)

    def edges(self) -> list[tuple[str, str]]:
        """Return (dependency, task) pairs for existing dependencies."""
        return [(dep, task_id) for task_id in sorted(self.tasks, key=lambda name: self.tasks[name].number)
                for dep in self._edges(task_id)]
