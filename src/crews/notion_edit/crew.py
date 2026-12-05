"""노션 편집안 Crew — AI 모델이 검색 결과를 검증하여 블록 단위 편집안을 쓴다

노션은 읽기만 한다. 반영은 CLAUDE.md "노션 작성 원칙"에 따라 브라우저 UI에서 하므로 쓰기 도구를 연결하지 않는다.
"""

from typing import List

from crewai import Agent, Crew, Process, Task
from crewai.project import CrewBase, agent, crew, task
from crewai.agents.agent_builder.base_agent import BaseAgent

from src.config.llm import get_llm, HIGH_PERF_MODEL
from src.tools.notion_tools import (
    read_notion_page,
    read_notion_page_full,
    search_notion_blocks,
)


@CrewBase
class NotionEditCrew:
    """AI 모델이 검색 결과를 분석하여 노션 블록 단위 편집안을 쓰는 Crew (노션 읽기 전용)"""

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
            ],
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
