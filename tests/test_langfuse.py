from dotenv import load_dotenv

load_dotenv()

from langfuse import get_client

langfuse = get_client()

with langfuse.start_as_current_observation(
    as_type="span",
    name="tbot-connection-test",
) as span:
    span.update(
        input={"message": "Hello TBot"},
        output={"status": "success"},
    )

langfuse.flush()

print("Trace sent!")
