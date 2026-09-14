@echo off
if not defined ENGINE_AGENT_MCP_CALL_LOG set ENGINE_AGENT_MCP_CALL_LOG=D:\ENGINE_AGENT\mcp_call_log.jsonl
"D:\Anaconda\envs\langgraph_agent\python.exe" -u "D:\ENGINE_AGENT\scripts\mcp_server.py"
