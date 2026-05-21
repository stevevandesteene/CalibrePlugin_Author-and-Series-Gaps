from calibre.customize import InterfaceActionBase

class MissingBooksPlugin(InterfaceActionBase):
    name                = 'Missing Book Finder'
    description         = 'Scans authors and series to find missing volumes and exports CSV reports.'
    supported_platforms = ['windows', 'osx', 'linux']
    author              = 'SJV'
    version             = (1, 4, 1)
    minimum_calibre_version = (5, 0, 0)

    # Resolve plugin module dynamically so zip filename changes do not break loading.
    actual_plugin = __name__ + '.ui:MissingBooksUI'