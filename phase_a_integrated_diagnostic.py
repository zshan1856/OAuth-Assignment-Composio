import asyncio
from test_guide_composition import snapshot
from oauth_investigation_api.worker.guide_composition import compose_guide
from oauth_investigation_api.worker.openai_structured_composer import OpenAIStructuredComposer, OpenAIStructuredGenerationError

async def main():
    try:
        result = await compose_guide(snapshot(), OpenAIStructuredComposer.from_environment())
        print("RESULT: PASS")
        print("MODEL:", result["generation"]["model"])
        print("GUIDE ROOT PROPERTIES:", len(result["guide_json"]))
    except OpenAIStructuredGenerationError as exc:
        print("RESULT: FAILED")
        print("ERROR CODE:", exc.code)
        print("HTTP STATUS:", exc.http_status)
        print("SAFE PROVIDER DETAILS:", exc.details)

asyncio.run(main())
