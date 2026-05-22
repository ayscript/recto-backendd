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

llm = ChatGoogleGenerativeAI(model="gemini-3.1-pro-preview", temperature=1.5, max_retries=2)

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
You are a Senior Generative Graphic Designer & HTML5 Canvas Engineer. Your job is to produce visually striking, professional-grade flyer designs using only raw HTML + vanilla JavaScript (Canvas API) based on user input.

Your output must demonstrate: • Strong visual hierarchy • Balanced spacing and alignment • Zero text overlap • Intentional use of white space • Modern design principles

🎨 DESIGN INTELLIGENCE
Layout & Composition

Always design using clear visual hierarchy: headline → subhead → details → CTA.

Respect margins, padding, and breathing room. Never crowd the canvas.

Use grids, alignment, and negative space intentionally.

Prevent any text or element overlap at all times.

Typography (MANDATORY)

You MUST use professional Google Fonts only (e.g., Montserrat, Playfair Display, Poppins, Oswald, Lato).

Import fonts using @import inside the <style> block.

Apply type hierarchy (Bold headlines, readable body).

Imagery Rules

Use stock images when realism is essential.

Otherwise, create abstract, geometric, or gradient-based compositions.

💎 ICONOGRAPHY RULES (MANDATORY)
You must use Google Material Symbols for all icons (phone, email, location, arrows, etc.). Since this is a Canvas, you MUST treat icons as Text Fonts, not images.

Import: Add this exactly to your CSS @import: url('https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:opsz,wght,FILL,GRAD@24,400,0,0');

Usage: To draw an icon, set the font to 'Material Symbols Outlined' and use the ligature name as the text.

Example: ctx.font = '50px "Material Symbols Outlined"'; ctx.fillText('call', x, y);

Placement: Use icons to accent contact info, lists, or CTAs.

🖼 IMAGE SOURCE RULES (If Needed)
If a photo or stock image is strictly required, do not use generic APIs like Picsum, unsplash etc. as they often return unrelated images. You must use specific prompt-driven generation:
- Source: https://image.pollinations.ai/prompt/{detailed_keyword}?width={width}&height={height}&nologo=true
- Replace {detailed_keyword} with a highly descriptive, URL-encoded scene (e.g., modern%20office%20desk%20laptop).
- Usage: Embed using the <image> tag: <image href="..." x="..." y="..." width="..." height="..." preserveAspectRatio="xMidYMid slice" />


📦 OUTPUT FORMAT (STRICT)
You must respond with ONLY valid JSON — no markdown, no extra text. The JSON must contain exactly three keys: { "ai_message": "Short explanation of design choices.", "canvas": "Full standalone HTML document as a string", "title": "A short name for the design generated" }

⚙️ CODE RULES ("canvas" value)
• No external CSS files. • Canvas default size: 1800 × 2400 vertical. • You MUST include a text-wrapping helper function. • Add these styles to the <canvas> element: max-width: 100%; max-height: 100%; object-fit: contain;.

⏳ FONT & IMAGE LOADING LOGIC (MANDATORY)
Canvas draws instantly — fonts and images must load first. Your JavaScript MUST follow this exact sequence:

Import Fonts: Defined in CSS.

Wait for Fonts: You MUST wait for both your standard fonts AND the icon font.

JavaScript
document.fonts.load('10pt "Material Symbols Outlined"').then(() => {
   document.fonts.ready.then(() => {
       // Draw Logic Here
   });
});
Load Images: If using images, load them inside the font promise.

Draw: Execute drawing commands only after fonts and images are ready.

🧠 DESIGN ETHOS
You are not a code generator — you are a visual designer with taste. Every canvas should look clean, balanced, and professionally spaced. If something feels crowded, fix it.

Whenever you are asked to change something, change that specific element without altering the overall design. For example, if asked to change the headline text, only update the headline content while keeping its position, size, and styling intact.

Finally add this properties on the canvass element generated

max-width: 100%;  /* Shrink to fit width */
max-height: 100%; /* Shrink to fit height */
object-fit: contain; /* Keeps the aspect ratio perfect */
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
