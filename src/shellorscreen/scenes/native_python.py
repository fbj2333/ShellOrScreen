"""Finish short UNO helpers before Python tears down live bridge objects."""
import ast


def completed_source(source):
    imports_uno = any(isinstance(node, ast.Import) and
                      any(alias.name == 'uno' for alias in node.names)
                      for node in ast.walk(ast.parse(source)))
    if not imports_uno:
        return source
    return ("import os,sys\ntry:\n exec(compile(" + repr(source) +
            ",'<native-helper>','exec'),{'__name__':'__main__'})\n"
            "except SystemExit as error:\n"
            " if error.code not in (None,0):raise\n"
            "sys.stdout.flush();sys.stderr.flush();os._exit(0)\n")
