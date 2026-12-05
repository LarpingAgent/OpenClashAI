import importlib.abc
import importlib.machinery
import sys
import types
PASS_THROUGH = {'no_grad', 'inference_mode', 'enable_grad', 'script', 'ignore', 'export', 'unused', 'compile', 'script_method', 'jit'}

class NotHere(RuntimeError):
    pass

class _Inert:

    def __init__(self, path='torch'):
        object.__setattr__(self, '_path', path)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return _Inert(f'{self._path}.{name}')

    def __call__(self, *args, **kwargs):
        return _Inert(f'{self._path}()')

    def _no(self, *args, **kwargs):
        raise NotHere(f'{self._path}: PyTorch is not on this computer (the model runs on the server)')
    __bool__ = __int__ = __float__ = __index__ = __len__ = __iter__ = __array__ = __contains__ = _no
    __getitem__ = __setitem__ = _no
    __add__ = __radd__ = __sub__ = __rsub__ = __mul__ = __rmul__ = __truediv__ = __rtruediv__ = _no
    __lt__ = __le__ = __gt__ = __ge__ = __neg__ = __matmul__ = _no
    __hash__ = object.__hash__

    def __eq__(self, other):
        return self is other

    def __repr__(self):
        return f'<no torch: {self._path}>'

class _Meta(type):

    def __getattr__(cls, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return _name(f'{cls.__qualname__}.{name}')

    def __call__(cls, *args, **kwargs):
        if cls.__dict__.get('_torch_name'):
            if len(args) == 1 and (not kwargs) and isinstance(args[0], types.FunctionType):
                return args[0]
            return _Inert(f'{cls._path}()')
        return super().__call__(*args, **kwargs)

    def __or__(cls, other):
        return cls

    def __ror__(cls, other):
        return cls

    def __getitem__(cls, item):
        return cls

class _Stub(metaclass=_Meta):
    _path = 'torch'

    def __init__(self, *args, **kwargs):
        raise NotHere(f'{type(self).__name__}: PyTorch is not on this computer (the model runs on the server)')

    def __init_subclass__(cls, **kwargs):
        pass

class _Decorator:

    def __init__(self, path):
        self._path = path

    def __call__(self, *args, **kwargs):
        if len(args) == 1 and (not kwargs) and isinstance(args[0], (types.FunctionType, type)):
            return args[0]
        return self

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return _name(f'{self._path}.{name}')

    def __enter__(self):
        raise NotHere(f'{self._path}: PyTorch is not on this computer')

    def __exit__(self, *exc):
        return False

def _name(path: str):
    leaf = path.rsplit('.', 1)[-1]
    if leaf in PASS_THROUGH:
        return _Decorator(path)
    return _Meta(leaf, (_Stub,), {'_path': path, '__module__': 'torch', '_torch_name': True})

class _Module(types.ModuleType):

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        value = _name(f'{self.__name__}.{name}')
        setattr(self, name, value)
        return value

class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):

    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith('torch.'):
            return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
        return None

    def create_module(self, spec):
        module = _Module(spec.name)
        module.__path__ = []
        return module

    def exec_module(self, module):
        pass
sys.meta_path.insert(0, _Finder())
_self = sys.modules[__name__]
_self.__class__ = _Module
__version__ = '0 (stand-in: no PyTorch on this computer)'
