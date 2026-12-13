"""서기관리 Crew (문서 감사 + CHANGELOG 동기화 + 노션 편집안 초안)

노션은 읽기만 한다(문서 감사와 편집안 담당). 반영은 노션 편집 에이전트(`NotionEditCrew`)가 하므로
노션 쓰기 도구와 레포 파일 쓰기 도구를 연결하지 않는다. 산출물은 각 Task의 output_file로만 남긴다.
"""

from crewai import Agent, Crew, Process, Task
from crewai.project import CrewBase, agent, crew, task
from crewai.agents.agent_builder.base_agent import BaseAgent
from typing import List

from src.config.llm import get_llm, HIGH_PERF_MODEL
from src.tools.file_tools import list_directory_recursive, read_file
from src.tools.notion_tools import (
    list_notion_pages,
    read_notion_page,
    read_notion_page_full,
    search_notion_blocks,
    query_notion_database,
)


@CrewBase
class DocumentationCrew:
    """문서 정합성 검증, 변경 이력 관리, 노션 편집안 초안 Crew (노션 읽기 전용)"""

    agents: List[BaseAgent]
    tasks: List[Task]

    agents_config = "config/agents.yaml"
    tasks_config = "config/tasks.yaml"

    @agent
    def doc_secretary(self) -> Agent:
        return Agent(
            config=self.agents_config["doc_secretary"],
            llm=get_llm(HIGH_PERF_MODEL),
            tools=[
                list_directory_recursive,
                read_file,
                list_notion_pages,
                read_notion_page,
                read_notion_page_full,
                search_notion_blocks,
                query_notion_database,
            ],
            allow_delegation=False,
            verbose=True,
        )

    @task
    def doc_audit(self) -> Task:
        return Task(
            config=self.tasks_config["doc_audit"],
        )

    @task
    def changelog_update(self) -> Task:
        return Task(
            config=self.tasks_config["changelog_update"],
        )

    @task
    def notion_draft(self) -> Task:
        return Task(
            config=self.tasks_config["notion_draft"],
        )

    @crew
    def crew(self) -> Crew:
        return Crew(
            agents=self.agents,
            tasks=self.tasks,
            process=Process.sequential,
            verbose=True,
        )
