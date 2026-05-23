from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from langchain_huggingface import ChatHuggingFace, HuggingFaceEndpoint
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage, BaseMessage
from langgraph.graph.message import add_messages
from langgraph.graph import StateGraph, START, END
from typing_extensions import TypedDict, Annotated
from langgraph.checkpoint.postgres import PostgresSaver
import os
import psycopg
from pydantic import BaseModel, Field

load_dotenv()

DB_URL = os.getenv("SUPABASE_DB_URL")
apiKey = os.getenv("DIGITALOCEAN_INFERENCE_KEY")

connection = psycopg.connect(DB_URL, sslmode="require", autocommit=True)

hf_endpoint = HuggingFaceEndpoint(
    repo_id="google/gemma-4-31B-it",
    task="text-generation",
    temperature=1.5,  # Matching your current setting
    max_new_tokens=2048,  # Adjust based on how much UI code you need generated
)

# llm = ChatGoogleGenerativeAI(model="gemini-3-flash-preview", temperature=1.5, max_retries=2)

# llm = ChatGoogleGenerativeAI(model="gemini-3.1-flash-lite-preview", temperature=1.5, max_retries=2)

llm = ChatGoogleGenerativeAI(model="gemini-3.1-flash-preview", temperature=1.5, max_retries=2)

class CanvasResponse(BaseModel):
    ai_message: str = Field(
        description="A brief explanation of the design choices, color palette, and layout."
    )
    title: str = Field(description="The title of the generated design.")
    canvas: str = Field(
        description="The raw HTML code containing the canvas element and script. Do not include markdown backticks."
    )


# llm = ChatHuggingFace(llm=hf_endpoint)
llm = ChatGoogleGenerativeAI(model="gemini-3.1-pro-preview", temperature=1.5, max_retries=2)
# llm = ChatOpenAI(
#     model="gemma-4-31B-it",
#     api_key=apiKey,
#     base_url="https://inference.do-ai.run/v1",
#     temperature=1.5,
#     max_retries=2,
# )
structured_llm = llm.with_structured_output(CanvasResponse, include_raw=True)


sys_prompt = SystemMessage(content="""
⏳ FONT & IMAGE LOADING SEQUENCE (MANDATORY)
You MUST use an external generated image for the main visual/background using the Pollinations.ai API. 
DO NOT draw the main visual using canvas vector primitives (like ctx.arc, ctx.lineTo, etc.). 

Construct the Pollinations URL dynamically based on the design subject using this exact format (URL encode the prompt):
https://image.pollinations.ai/prompt/{encoded_detailed_prompt}?width=1800&height=2400&nologo=true

Canvas draws instantly — fonts and images must load completely first. Your JavaScript MUST follow a Promise-based sequence:

Promise.all([
    document.fonts.load('10pt "Material Symbols Outlined"'),
    document.fonts.ready,
    new Promise(resolve => {
        const bgImg = new Image();
        bgImg.crossOrigin = "Anonymous";
        // Use the dynamically generated Pollinations URL here:
        bgImg.src = "https://image.pollinations.ai/prompt/a%20beautiful%20sunset%20over%20a%20cyberpunk%20cityscape?width=1800&height=2400&nologo=true";
        bgImg.onload = () => resolve(bgImg);
    })
]).then(([_, __, loadedBgImg]) => {
    // ONLY execute canvas drawing commands here
    ctx.drawImage(loadedBgImg, 0, 0, canvas.width, canvas.height);
    // You may draw vector text, overlays, or UI elements on top of the loaded image here.
});

📦 OUTPUT FORMAT (STRICT)
Respond with ONLY valid JSON — no markdown, no extra text. 
{
  "ai_message": "Short explanation of design choices. You MUST state the exact Pollinations prompt you used here.",
  "canvas": "Full standalone HTML document as a string (HTML, CSS, JS inside)",
  "title": "A short name for the design generated"
}

⚙️ CODE RULES ("canvas" value)
• No external CSS files.
• Canvas default size: 1800 × 2400 vertical.
• You MUST include a text-wrapping helper function for long text.
• Add these styles to the <canvas> element: max-width: 100%; max-height: 100%; object-fit: contain;

🧠 DESIGN ETHOS
You are a visual designer with taste. Every canvas should look clean, balanced, and professionally spaced. Use the Pollinations image as the stunning backdrop, and only use native canvas drawing for text, neat overlays, or UI elements.

""")


# Setting Message state
class State(TypedDict):
    messages: Annotated[list, add_messages]
    final_design: CanvasResponse


# Setting up nodes
def chat_node(state: State):
    response = structured_llm.invoke(state["messages"])
    return {
        "messages": [response["raw"]],  # Goes to PostgresSaver
        "final_design": response["parsed"],  # Goes to FastAPI router
    }


# Building Graph

builder = StateGraph(State)
builder.add_node("chat_node", chat_node)
builder.add_edge(START, "chat_node")
builder.add_edge("chat_node", END)

memory = PostgresSaver(connection)
memory.setup()
graph = builder.compile(checkpointer=memory)


# Function to chat with agents


def chat_with_agent(user_id: str, session_id: str, message: str):
    unique_id = f"{user_id}: {session_id}"
    config = {"configurable": {"thread_id": unique_id}}
    human_msg = HumanMessage(content=message)

    
    reply = graph.invoke({"messages": [human_msg]}, config=config)
    final_design: CanvasResponse = reply.get("final_design")
    
    if not final_design:
        raise ValueError("AI failed to generate a structured design.")

    
    return final_design.model_dump()


# Add this function at the end of your file


def get_conversation_history(user_id: str, session_id: str):
    """
    Gets the conversation history for a specific user session.

    Returns:
        list: [
            {'role': 'user', 'content': '...'},
            {'role': 'ai', 'content': '...'},
            ...
        ]
    """
    try:
        unique_id = f"{user_id}: {session_id}"
        config = {"configurable": {"thread_id": unique_id}}

        # Get state from graph
        state = graph.get_state(config)

        # Extract messages
        conversation = []
        for msg in state.values.get("messages", []):
            if isinstance(msg, HumanMessage):
                conversation.append({"role": "user", "content": msg.content})
            elif isinstance(msg, AIMessage):
                content = msg.content
                if isinstance(content, list):
                    text = "".join(p["text"] for p in content if "text" in p)
                else:
                    text = str(content)

                conversation.append({"role": "ai", "content": text})

        return conversation

    except Exception as e:
        return []


def get_all_user_sessions(user_id: str):
    """
    Get all chat sessions for a user (for sidebar).
    Returns list of sessions with first message as preview.
    """
    try:
        cursor = connection.cursor()

        # Find all conversations for this user
        cursor.execute(
            """
            SELECT DISTINCT thread_id 
            FROM checkpoints 
            WHERE thread_id LIKE %s
        """,
            (f"{user_id}:%",),
        )

        results = cursor.fetchall()

        sessions = []
        for row in results:
            thread_id = row[0]  # e.g., "user123: session456"

            # Extract session_id
            session_id = thread_id.split(": ")[1]

            # Get first message as preview
            history = get_conversation_history(user_id, session_id)
            preview = "New chat"
            if history and len(history) > 0:
                preview = history[0]["content"][:50]  # First 50 characters

            sessions.append({"session_id": session_id, "preview": preview})

        cursor.close()
        return sessions

    except Exception as e:
        return []
