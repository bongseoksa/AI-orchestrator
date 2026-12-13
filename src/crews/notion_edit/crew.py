"""노션 편집 Crew — AI 모델이 검색 결과를 검증하여 블록 단위 편집안을 쓰고 노션에 반영한다

CLAUDE.md "노션 작성 원칙": 노션 편집은 에이전트가 노션 API 도구로 한다.
`apply`가 아니면(`main.py notion-edit --dry-run`) 쓰기 도구를 연결하지 않고 편집안만 쓴다.
블록 삭제 도구는 연결하지 않는다(삭제는 CLI `main.py notion delete`).
"""

from typing import List

from crewai import Agent, Crew, Process, Task
from crewai.project import CrewBase, agent, crew, task
from crewai.agents.agent_builder.base_agent import BaseAgent

from src.config.llm import get_llm, HIGH_PERF_MODEL
from src.tools.notion_tools import (
    append_to_notion_page,
    insert_after_notion_block,
    read_notion_page,
    read_notion_page_full,
    search_notion_blocks,
    update_notion_block,
)

WRITE_TOOLS = [update_notion_block, insert_after_notion_block, append_to_notion_page]


@CrewBase
class NotionEditCrew:
    """AI 모델이 검색 결과를 분석하여 노션 블록 단위 편집안을 쓰고 반영하는 Crew"""

    def __init__(self, apply: bool = True) -> None:
        self.apply = apply

    agents: List[BaseAgent]
    tasks: List[Task]

    agents_config = "config/agents.yaml"
    tasks_config = "config/tasks.yaml"

    @agent
    def notion_editor(self) -> Agent:
        return Agent(
            config=self.agents_config["notion_editor"],
            llm=get_llm(HIGH_PERF_MODEL),
            tools=[
                read_notion_page,
                read_notion_page_full,
                search_notion_blocks,
            ] + (WRITE_TOOLS if self.apply else []),
            allow_delegation=False,
            verbose=True,
        )

    @task
    def edit_notion(self) -> Task:
        return Task(
            config=self.tasks_config["edit_notion"],
        )

    @crew
    def crew(self) -> Crew:
        return Crew(
            agents=self.agents,
            tasks=self.tasks,
            process=Process.sequential,
            verbose=True,
        )
