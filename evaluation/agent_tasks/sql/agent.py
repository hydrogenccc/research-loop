"""把用户的问题变成 SQL，去数据库里查出答案。"""


def answer(question, hint, tables, ask, query):
    """hint 是业务说明，tables 是各表的列名，ask(提示词) 返回模型的回答，query(sql) 返回查到的行。返回最终的 SQL。"""
    reply = ask(f"SQLite tables:\n{tables}\n\nWrite one SQL query that answers this question. "
                f"Reply with the SQL only.\n{question}")
    return reply.replace("```sql", "").replace("```", "").strip()
