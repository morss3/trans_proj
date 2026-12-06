from settings import create_opencode_model
llm = create_opencode_model()
response = llm.invoke("Привет! Скажи одним предложением, кто ты.")
print(response.content)