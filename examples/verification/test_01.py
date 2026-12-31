import asyncio
from logicore import Agent

# Define a custom tool
def calculate(expression: str) -> str:
    """Calculate a mathematical expression safely (no eval).
    
    Args:
        expression: Mathematical expression to evaluate (e.g., "2 + 2")
    
    Returns:
        The result of the calculation
    """
    import ast
    import operator

    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
        ast.UAdd: operator.pos,
        ast.USub: operator.neg,
    }

    def _eval(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.operand))
        raise ValueError(f"Unsupported expression node: {type(node).__name__}")

    try:
        tree = ast.parse(expression, mode="eval")
        return str(_eval(tree.body))
    except Exception as e:
        return f"Error: {e}"

async def main():
    # Create agent with your tool - use provider="ollama" for native Ollama API
    agent = (
        Agent(
            provider="gemini",
            model="gemini-3.1-flash-lite",
            system_prompt="You are a helpful math assistant. Use the provided tools to answer questions.",
        )
        .configure_prompt(role="Math Assistant")
        .configure_telemetry(debug=True)
        .configure_tools(tools=[calculate])
    )
    
    # Stream with the unified AgentRunResult API
    run = await agent.astream("What is 15 * 23?")
    async for tok in run.tokens():
        print(tok, end="", flush=True)
    resp = await run
    print()

if __name__ == "__main__":
    asyncio.run(main())
